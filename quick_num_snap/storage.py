from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re

from PIL import Image

from .annotator import AnnotationSession
from .logging_utils import get_logger


logger = get_logger("storage")
LAYERS_SUBDIR = ".layers"
_STEM_RE = re.compile(r"^snap_(\d{8}_\d{6}_\d{3})(?:_(\d+))?$")
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


@dataclass
class SavedCapture:
    stem: str
    png_path: Path
    txt_path: Path
    created_at: datetime
    text: str


def _layers_dir(temp_dir: Path) -> Path:
    d = temp_dir / LAYERS_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def raw_image_path_for(temp_dir: Path, stem: str) -> Path:
    return temp_dir / LAYERS_SUBDIR / f"{stem}.raw.png"


def layers_json_path_for(temp_dir: Path, stem: str) -> Path:
    return temp_dir / LAYERS_SUBDIR / f"{stem}.layers.json"


OWNED_MANIFEST = "owned_captures.txt"


def _manifest_path(temp_dir: Path) -> Path:
    return temp_dir / LAYERS_SUBDIR / OWNED_MANIFEST


def _read_owned_stems(temp_dir: Path) -> set[str]:
    path = _manifest_path(temp_dir)
    try:
        return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}
    except FileNotFoundError:
        return set()
    except OSError as exc:
        logger.warning("讀取擷圖清單 %s 失敗：%s", path, exc)
        return set()


def _write_owned_stems(temp_dir: Path, stems: set[str]) -> None:
    path = _manifest_path(temp_dir)
    try:
        _layers_dir(temp_dir)
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(sorted(stems)) + ("\n" if stems else ""), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("寫入擷圖清單 %s 失敗：%s", path, exc)


def _mark_owned(temp_dir: Path, stem: str, old_stem: str | None = None) -> None:
    stems = _read_owned_stems(temp_dir)
    if old_stem:
        stems.discard(old_stem)
    stems.add(stem)
    _write_owned_stems(temp_dir, stems)


def _is_owned_capture(png_path: Path, owned: set[str]) -> bool:
    """只有本工具產生的擷圖才可被自動清理：預設 snap_ 檔名，或記錄在擷圖清單中（含改名後的檔案）。"""
    return bool(_STEM_RE.match(png_path.stem)) or png_path.stem in owned


def sanitize_capture_stem(raw_name: str) -> str:
    """清理使用者輸入的檔名（自動去除副檔名與 Windows 非法字元）。"""
    cleaned = (raw_name or "").strip()
    for ext in (".png", ".txt", ".jpg", ".jpeg"):
        if cleaned.lower().endswith(ext):
            cleaned = cleaned[: -len(ext)].strip()
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", cleaned)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        raise ValueError("檔名不可為空白")
    if cleaned.upper() in _RESERVED_WIN_NAMES or cleaned.lower() == "latest":
        cleaned = f"snap_{cleaned}"
    return cleaned[:120]


def _list_capture_pngs(temp_dir: Path) -> list[Path]:
    """列出暫存資料夾頂層所有擷圖 .png（包含預設 snap_* 與使用者 F2 改名後的圖片）。"""
    if not temp_dir.exists():
        return []
    return [p for p in temp_dir.glob("*.png") if p.is_file()]


def _capture_order_key(png_path: Path) -> tuple[str, int, float]:
    """優先依 snap_ 時間戳排序，若已改名則依檔案建立時間 (st_ctime) 排序，保持時間軸穩定。"""
    try:
        ctime = png_path.stat().st_ctime
    except OSError:
        ctime = 0.0

    m = _STEM_RE.match(png_path.stem)
    if m:
        ts_part = m.group(1)
        seq_part = int(m.group(2)) if m.group(2) is not None else 0
        return (ts_part, seq_part, ctime)

    dt_str = datetime.fromtimestamp(ctime).strftime("%Y%m%d_%H%M%S_%f")[:-3]
    return (dt_str, 0, ctime)


def _created_datetime_for(png_path: Path) -> datetime:
    m = _STEM_RE.match(png_path.stem)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S_%f")
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(png_path.stat().st_ctime)
    except OSError:
        return datetime.now()


def sync_latest_txt(temp_dir: Path) -> None:
    """確保 latest.txt 永遠且只反映『目前最新一張擷圖』的文字內容。"""
    if not temp_dir.exists():
        return
    png_files = sorted(_list_capture_pngs(temp_dir), key=_capture_order_key, reverse=True)
    latest_file = temp_dir / "latest.txt"
    if not png_files:
        try:
            latest_file.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("清理空白 latest.txt 失敗：%s", exc)
        return

    newest_txt_path = png_files[0].with_suffix(".txt")
    try:
        newest_text = newest_txt_path.read_text(encoding="utf-8", errors="replace") if newest_txt_path.exists() else ""
        latest_file.write_text(newest_text, encoding="utf-8")
    except OSError as exc:
        logger.warning("同步更新 latest.txt 失敗：%s", exc)


def save_capture_pair(
    image: Image.Image,
    text: str,
    temp_dir: Path,
    max_items: int = 100,
    now: datetime | None = None,
    raw_image: Image.Image | None = None,
    layers: list[dict] | None = None,
    badge_color: str = "#E53935",
    custom_stem: str | None = None,
) -> SavedCapture:
    """靜默儲存合成後圖片 (.png)、文字 (.txt)，並在有標號時保存原始底圖與圖層設定。"""
    temp_dir.mkdir(parents=True, exist_ok=True)
    ts = now or datetime.now()
    if custom_stem and custom_stem.strip():
        base_stem = sanitize_capture_stem(custom_stem)
    else:
        base_stem = f"snap_{ts.strftime('%Y%m%d_%H%M%S_%f')[:-3]}"

    stem = base_stem
    counter = 1
    while (temp_dir / f"{stem}.png").exists() or (temp_dir / f"{stem}.txt").exists():
        stem = f"{base_stem}_{counter}"
        counter += 1

    png_path = temp_dir / f"{stem}.png"
    txt_path = temp_dir / f"{stem}.txt"
    _renamed_txt.pop(txt_path, None)  # 舊名字被新擷圖重新使用

    image.convert("RGB").save(png_path, format="PNG")
    normalized_text = (text or "").replace("\r\n", "\n").strip()
    txt_path.write_text(normalized_text, encoding="utf-8")

    # 僅在實際有標號圖層時才寫入原始底圖與圖層 JSON，無標號時不重複存兩份 PNG
    if layers:
        try:
            _layers_dir(temp_dir)
            base_to_save = (raw_image if raw_image is not None else image).convert("RGB")
            base_to_save.save(raw_image_path_for(temp_dir, stem), format="PNG")
            payload = {
                "version": 1,
                "badge_color": badge_color,
                "items": layers,
            }
            layers_json_path_for(temp_dir, stem).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("儲存非破壞性圖層資料失敗 (%s)：%s", stem, exc)

    _mark_owned(temp_dir, stem)
    prune_old_captures(temp_dir, max_items=max_items)
    sync_latest_txt(temp_dir)

    return SavedCapture(
        stem=stem,
        png_path=png_path,
        txt_path=txt_path,
        created_at=ts,
        text=normalized_text,
    )


# 改名前的 .txt 路徑 → 改名後路徑。OCR 可能在改名之後才完成，需據此寫到正確的檔案。
_renamed_txt: dict[Path, Path] = {}


def current_txt_path(txt_path: Path) -> Path:
    """若擷圖在 OCR 完成前已改名，回傳改名後的 .txt 路徑。"""
    seen: set[Path] = set()
    while txt_path in _renamed_txt and txt_path not in seen:
        seen.add(txt_path)
        txt_path = _renamed_txt[txt_path]
    return txt_path


def rename_capture(cap: SavedCapture, new_raw_name: str) -> SavedCapture:
    """將既有擷圖的 .png、.txt 與隱藏的 .raw.png / .layers.json 同步重新命名。"""
    new_stem = sanitize_capture_stem(new_raw_name)
    temp_dir = cap.png_path.parent
    if new_stem == cap.stem:
        return cap

    new_png = temp_dir / f"{new_stem}.png"
    new_txt = temp_dir / f"{new_stem}.txt"
    new_raw = raw_image_path_for(temp_dir, new_stem)
    new_json = layers_json_path_for(temp_dir, new_stem)

    # 允許僅大小寫變更；否則若目標檔已存在則拒絕覆蓋
    same_case_fold = new_stem.lower() == cap.stem.lower()
    if not same_case_fold and (new_png.exists() or new_txt.exists()):
        raise FileExistsError(f"檔名「{new_stem}」已存在，請使用其他名稱")

    old_raw = raw_image_path_for(temp_dir, cap.stem)
    old_json = layers_json_path_for(temp_dir, cap.stem)

    if cap.png_path.exists():
        cap.png_path.rename(new_png)
    if cap.txt_path.exists():
        cap.txt_path.rename(new_txt)
    else:
        new_txt.write_text(cap.text or "", encoding="utf-8")

    if old_raw.exists():
        old_raw.rename(new_raw)
    if old_json.exists():
        old_json.rename(new_json)

    _renamed_txt.pop(new_txt, None)
    _renamed_txt[cap.txt_path] = new_txt
    _mark_owned(temp_dir, new_stem, old_stem=cap.stem)
    sync_latest_txt(temp_dir)
    return SavedCapture(
        stem=new_stem,
        png_path=new_png,
        txt_path=new_txt,
        created_at=cap.created_at,
        text=cap.text,
    )


def load_capture_layers(cap: SavedCapture, default_badge_color: str = "#E53935") -> tuple[Image.Image, AnnotationSession]:
    """載入某張暫存擷圖的乾淨底圖與獨立標號圖層（舊圖若無底圖檔則以現有 .png 作為底圖）。"""
    temp_dir = cap.png_path.parent
    raw_path = raw_image_path_for(temp_dir, cap.stem)
    json_path = layers_json_path_for(temp_dir, cap.stem)

    if raw_path.exists():
        with Image.open(raw_path) as im:
            base_img = im.convert("RGB")
    else:
        with Image.open(cap.png_path) as im:
            base_img = im.convert("RGB")

    badge_color = default_badge_color
    items_data: list[dict] = []
    if json_path.exists():
        try:
            parsed = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                badge_color = str(parsed.get("badge_color") or default_badge_color)
                items_data = list(parsed.get("items") or [])
            elif isinstance(parsed, list):
                items_data = parsed
        except Exception as exc:
            logger.warning("讀取圖層檔 %s 失敗：%s", json_path, exc)
            items_data = []

    session = AnnotationSession(default_scale=1.0, badge_color=badge_color)
    session.load_list(items_data)
    return base_img, session


def save_updated_capture_layers(
    cap: SavedCapture,
    base_image: Image.Image,
    session: AnnotationSession,
) -> Image.Image:
    """在編輯視窗移動/增刪圖層後重新合成 .png；若標號已全部清空則回收多餘的底圖複本。"""
    temp_dir = cap.png_path.parent
    raw_path = raw_image_path_for(temp_dir, cap.stem)
    json_path = layers_json_path_for(temp_dir, cap.stem)

    items_list = session.to_list()
    if not items_list:
        clean_img = base_image.convert("RGB")
        clean_img.save(cap.png_path, format="PNG")
        for extra in (raw_path, json_path):
            try:
                extra.unlink(missing_ok=True)
            except OSError:
                pass
        return clean_img

    _layers_dir(temp_dir)
    if not raw_path.exists():
        base_image.convert("RGB").save(raw_path, format="PNG")

    payload = {
        "version": 1,
        "badge_color": session.badge_color,
        "items": items_list,
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    final_img = session.render_onto_image(base_image)
    final_img.save(cap.png_path, format="PNG")
    return final_img


def update_capture_text(txt_path: Path, text: str) -> None:
    """更新指定圖片的 .txt 文字檔；僅當該圖片為最新一張擷圖時才同步更新 latest.txt。"""
    normalized_text = (text or "").replace("\r\n", "\n").strip()
    txt_path.parent.mkdir(parents=True, exist_ok=True)
    txt_path.write_text(normalized_text, encoding="utf-8")
    sync_latest_txt(txt_path.parent)


def prune_old_captures(temp_dir: Path, max_items: int = 100) -> int:
    if max_items <= 0 or not temp_dir.exists():
        return 0

    # 只清理本工具產生的擷圖，避免 temp_dir 指向既有資料夾（例如「圖片」）時刪到使用者自己的 PNG。
    owned = _read_owned_stems(temp_dir)
    png_files = sorted(
        (p for p in _list_capture_pngs(temp_dir) if _is_owned_capture(p, owned)),
        key=_capture_order_key,
        reverse=True,
    )
    removed = 0
    pruned_stems: set[str] = set()
    for old_png in png_files[max_items:]:
        stem = old_png.stem
        old_txt = old_png.with_suffix(".txt")
        old_raw = raw_image_path_for(temp_dir, stem)
        old_json = layers_json_path_for(temp_dir, stem)
        for target in (old_png, old_txt, old_raw, old_json):
            try:
                if target == old_png and target.exists():
                    removed += 1
                target.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("清理舊暫存檔 %s 失敗：%s", target, exc)
        if not old_png.exists():
            pruned_stems.add(stem)

    if pruned_stems & owned:
        _write_owned_stems(temp_dir, owned - pruned_stems)
    if removed > 0:
        sync_latest_txt(temp_dir)
    return removed


def list_recent_captures(temp_dir: Path, limit: int = 50) -> list[SavedCapture]:
    if not temp_dir.exists():
        return []

    png_files = sorted(_list_capture_pngs(temp_dir), key=_capture_order_key, reverse=True)
    results: list[SavedCapture] = []
    for png_path in png_files[: max(1, limit)]:
        txt_path = png_path.with_suffix(".txt")
        if not txt_path.exists():
            try:
                txt_path.write_text("", encoding="utf-8")
            except OSError as exc:
                logger.warning("補建空白文字檔 %s 失敗：%s", txt_path, exc)
        try:
            text_val = txt_path.read_text(encoding="utf-8", errors="replace") if txt_path.exists() else ""
        except OSError as exc:
            logger.warning("讀取文字檔 %s 失敗：%s", txt_path, exc)
            text_val = ""
        created_dt = _created_datetime_for(png_path)
        results.append(
            SavedCapture(
                stem=png_path.stem,
                png_path=png_path,
                txt_path=txt_path,
                created_at=created_dt,
                text=text_val,
            )
        )
    return results
