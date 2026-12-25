from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from io import BytesIO
import json
import os
import tempfile
import threading
from weakref import WeakValueDictionary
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


# 同一程序裡，OCR 背景執行緒與 Tk 的檔案操作需要共用同一把鎖。
_storage_lock = threading.RLock()


def _serialized(func):
    @wraps(func)
    def locked(*args, **kwargs):
        with _storage_lock:
            return func(*args, **kwargs)
    return locked


def _stamp(path: Path) -> list[int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _claim_legacy_latest(folder: Path) -> None:
    # 升級前只承認和舊版最新一筆圖文完全相符的 latest.txt。陌生內容保留原樣。
    latest = folder / "latest.txt"
    marker = folder / LAYERS_SUBDIR / "latest.stamp"
    if not latest.is_file() or marker.exists():
        return
    try:
        newest = max(_list_capture_pngs(folder), key=_capture_order_key, default=None)
        if newest is None or _owner(newest).exists():
            return
        manifest = folder / LAYERS_SUBDIR / "owned_captures.txt"
        known = manifest.is_file() and newest.stem in manifest.read_text(encoding="utf-8").splitlines()
        if (known or _STEM_RE.fullmatch(newest.stem) or layers_json_path_for(folder, newest.stem).is_file()):
            if latest.read_bytes() == newest.with_suffix(".txt").read_bytes():
                _layers_dir(folder)
                _atomic_text(marker, json.dumps(_stamp(latest)))
    except (OSError, UnicodeError):
        logger.warning("無法確認舊版 latest.txt 的歸屬，保留原檔")


def _atomic_text(path: Path, value: str) -> None:
    # 每次使用自己的同目錄暫存檔，失敗時原檔仍在。
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            f.write(value)
            f.close()
            tmp.replace(path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def open_png(path: Path) -> Image.Image:
    """只接受真正的 PNG。副檔名是 .png 的其他格式不交給 Pillow 的其他解析器處理。"""
    return Image.open(path, formats=("PNG",))


def _png_bytes(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _keep_creation_time(original: Path, f) -> None:
    """Windows：讓取代用的新檔沿用原檔的建立時間；改過名的擷圖靠它排序。"""
    if os.name != "nt" or not original.exists():
        return
    import msvcrt
    from ctypes import byref, windll, wintypes

    ticks = original.stat().st_ctime_ns // 100 + 116_444_736_000_000_000  # 1601 年起算，單位 100 奈秒
    created = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
    windll.kernel32.SetFileTime(wintypes.HANDLE(msvcrt.get_osfhandle(f.fileno())), byref(created), None, None)


def _write_files(folder: Path, files: list[tuple[Path, bytes]]) -> None:
    """全部先寫成暫存檔，確定都寫得完才依序換上；磁碟滿的時候，任何一個原檔都不會動到。"""
    temps: list[Path] = []
    try:
        for target, data in files:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
                temps.append(Path(f.name))
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                _keep_creation_time(target, f)
        for temp, (target, _data) in zip(temps, files):
            os.replace(temp, target)
    finally:
        for temp in temps:
            temp.unlink(missing_ok=True)


def _parts(png: Path) -> tuple[Path, ...]:
    return (png, png.with_suffix(".txt"), raw_image_path_for(png.parent, png.stem),
            layers_json_path_for(png.parent, png.stem))


def _owner(png: Path) -> Path:
    return png.parent / LAYERS_SUBDIR / f"{png.stem}.owner.json"


def _fingerprints(png: Path) -> list:
    return [_stamp(path) for path in _parts(png)]


def _owned(png: Path) -> bool:
    # 舊版只有檔名，無從證明現在仍是同一份檔案。允許讀取，但不自動刪除。
    try:
        stamps = json.loads(_owner(png).read_text(encoding="utf-8"))
        return bool(stamps and stamps[0] and stamps == _fingerprints(png))
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return False


def _record_owned(png: Path) -> None:
    try:
        _layers_dir(png.parent)
        _atomic_text(_owner(png), json.dumps(_fingerprints(png)))
    except OSError as exc:
        logger.warning("無法確認擷圖歸屬，略過自動清理：%s", exc)


@dataclass
class PendingText:
    path: Path
    stamp: list[int] | None


# 只保留仍有 OCR 工作參照的目標。改名時移動目標，舊檔名重新使用不會接手舊工作。
_pending: WeakValueDictionary[Path, PendingText] = WeakValueDictionary()


@_serialized
def pending_text(path: Path) -> PendingText:
    ticket = PendingText(path, _stamp(path))
    _pending[path] = ticket
    return ticket


@_serialized
def finish_pending_text(ticket: PendingText, text: str) -> Path | None:
    path = ticket.path
    if _pending.get(path) is not ticket or not ticket.stamp or ticket.stamp != _stamp(path):
        return None
    if not path.with_suffix(".png").is_file() or path.stat().st_size:
        return None
    update_capture_text(path, text)
    return path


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
    # v1.1.0 的自訂檔名沒有清單，仍須能載入已有的圖文配對。
    return [p for p in temp_dir.glob("*.png")
            if p.is_file() and p.stem.lower() != "latest" and p.with_suffix(".txt").is_file()]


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


@_serialized
def sync_latest_txt(temp_dir: Path) -> None:
    """只同步本工具建立的 latest.txt，避免覆蓋共用資料夾的同名私檔。"""
    if not temp_dir.exists():
        return
    latest = temp_dir / "latest.txt"
    marker = temp_dir / LAYERS_SUBDIR / "latest.stamp"
    try:
        if latest.exists() and (not marker.is_file() or
                                marker.read_text(encoding="utf-8") != json.dumps(_stamp(latest))):
            logger.warning("保留既有或外部修改的 latest.txt，略過同步")
            return
        candidates = [p for p in _list_capture_pngs(temp_dir) if _owned(p)]
        if not candidates:
            return
        newest = max(candidates, key=_capture_order_key)
        value = newest.with_suffix(".txt").read_text(encoding="utf-8")
        _atomic_text(latest, value)
        _atomic_text(marker, json.dumps(_stamp(latest)))
    except (OSError, UnicodeError) as exc:
        logger.warning("同步更新 latest.txt 失敗：%s", exc)


@_serialized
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
    _claim_legacy_latest(temp_dir)
    ts = now or datetime.now()
    if custom_stem and custom_stem.strip():
        base_stem = sanitize_capture_stem(custom_stem)
    else:
        base_stem = f"snap_{ts.strftime('%Y%m%d_%H%M%S_%f')[:-3]}"

    stem = base_stem
    counter = 1
    while any(p.exists() for p in _parts(temp_dir / f"{stem}.png")) or _owner(temp_dir / f"{stem}.png").exists():
        stem = f"{base_stem}_{counter}"
        counter += 1

    png_path = temp_dir / f"{stem}.png"
    txt_path = temp_dir / f"{stem}.txt"
    _pending.pop(txt_path, None)
    normalized_text = (text or "").replace("\r\n", "\n").strip()
    # --once 可能和常駐程序同時寫入，不可用開檔截斷的方式搶同一個名稱。
    with png_path.open("xb") as image_file:
        try:
            image.convert("RGB").save(image_file, format="PNG")
            image_file.close()
            with txt_path.open("x", encoding="utf-8") as text_file:
                text_file.write(normalized_text)
        except Exception:
            image_file.close()
            png_path.unlink(missing_ok=True)
            raise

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

    _record_owned(png_path)
    if not prune_old_captures(temp_dir, max_items=max_items):
        sync_latest_txt(temp_dir)

    return SavedCapture(
        stem=stem,
        png_path=png_path,
        txt_path=txt_path,
        created_at=ts,
        text=normalized_text,
    )


@_serialized
def rename_capture(cap: SavedCapture, new_raw_name: str) -> SavedCapture:
    """將既有擷圖的 .png、.txt 與隱藏的 .raw.png / .layers.json 同步重新命名。"""
    new_stem = sanitize_capture_stem(new_raw_name)
    temp_dir = cap.png_path.parent
    if new_stem == cap.stem:
        return cap

    new_png = temp_dir / f"{new_stem}.png"
    new_txt = temp_dir / f"{new_stem}.txt"
    pairs = list(zip(_parts(cap.png_path), _parts(new_png)))
    if not cap.png_path.is_file() or not cap.txt_path.is_file():
        raise FileNotFoundError("原始圖文已移動，請重新整理")
    owned = _owned(cap.png_path)
    if _owner(new_png).exists() and _owner(new_png) != _owner(cap.png_path):
        raise FileExistsError(f"檔名「{new_stem}」仍有舊紀錄，請使用其他名稱")
    if owned:
        pairs.append((_owner(cap.png_path), _owner(new_png)))
    for source, target in pairs:
        if target.exists() and source != target:
            raise FileExistsError(f"檔名「{new_stem}」已存在，請使用其他名稱")

    moved = []
    try:
        for source, target in pairs:
            if source.exists():
                source.rename(target)
                moved.append((source, target))
    except OSError:
        for source, target in reversed(moved):
            try:
                target.rename(source)
            except OSError:
                logger.exception("改名失敗且無法還原 %s，請保留檔案並重新整理", source)
        raise

    ticket = _pending.pop(cap.txt_path, None)
    if ticket:
        ticket.path = new_txt
        _pending[new_txt] = ticket
    sync_latest_txt(temp_dir)
    return SavedCapture(
        stem=new_stem,
        png_path=new_png,
        txt_path=new_txt,
        created_at=cap.created_at,
        text=cap.text,
    )


@_serialized
def load_capture_layers(cap: SavedCapture, default_badge_color: str = "#E53935") -> tuple[Image.Image, AnnotationSession]:
    """載入某張暫存擷圖的乾淨底圖與獨立標號圖層（舊圖若無底圖檔則以現有 .png 作為底圖）。"""
    temp_dir = cap.png_path.parent
    raw_path = raw_image_path_for(temp_dir, cap.stem)
    json_path = layers_json_path_for(temp_dir, cap.stem)

    # 圖片被外部換掉時，不可把前一張擷圖的隱藏底圖還原到新圖上。
    if _owner(cap.png_path).exists() and not _owned(cap.png_path):
        with open_png(cap.png_path) as im:
            return im.convert("RGB"), AnnotationSession(badge_color=default_badge_color)
    if raw_path.exists():
        with open_png(raw_path) as im:
            base_img = im.convert("RGB")
    else:
        with open_png(cap.png_path) as im:
            base_img = im.convert("RGB")

    badge_color = default_badge_color
    items_data: list[dict] = []
    unreadable = 0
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
            unreadable = 1

    session = AnnotationSession(default_scale=1.0, badge_color=badge_color)
    session.skipped_layers = unreadable + session.load_list(items_data, base_img.size)
    if session.skipped_layers:
        logger.warning("圖層檔 %s 內容損壞，略過 %d 個圖層", json_path, session.skipped_layers)
    return base_img, session


@_serialized
def save_updated_capture_layers(
    cap: SavedCapture,
    base_image: Image.Image,
    session: AnnotationSession,
    rendered: Image.Image | None = None,
) -> Image.Image:
    """在編輯視窗移動/增刪圖層後重新合成 .png；若標號已全部清空則回收多餘的底圖複本。

    rendered：呼叫端已合成好的圖片，不必再合成一次。"""
    temp_dir = cap.png_path.parent
    raw_path = raw_image_path_for(temp_dir, cap.stem)
    json_path = layers_json_path_for(temp_dir, cap.stem)

    if not cap.png_path.is_file():
        raise FileNotFoundError("擷圖已移動或清理，請重新整理")
    owned = _owned(cap.png_path)
    if not owned and _owner(cap.png_path).exists():
        raise OSError("檔案已由外部修改，為避免覆蓋請改用新的擷圖")
    items_list = session.to_list()
    # 主圖排第一個：它最可能被看圖軟體鎖住，這時其他檔案都還沒動。
    if items_list:
        final_img = rendered if rendered is not None else session.render_onto_image(base_image)
        files = [(cap.png_path, _png_bytes(final_img))]
        if not raw_path.exists():
            files.append((raw_path, _png_bytes(base_image.convert("RGB"))))
        payload = {
            "version": 1,
            "badge_color": session.badge_color,
            "items": items_list,
        }
        files.append((json_path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")))
    else:
        final_img = base_image.convert("RGB")
        files = [(cap.png_path, _png_bytes(final_img))]
    try:
        _write_files(_layers_dir(temp_dir), files)
        if not items_list:
            for extra in (raw_path, json_path):
                try:
                    extra.unlink(missing_ok=True)
                except OSError:
                    pass
    finally:
        # 中途失敗也要更新歸屬，不然之後會被當成「外部修改過」，再也不能存。
        if owned:
            _record_owned(cap.png_path)
    return final_img


@_serialized
def update_capture_text(txt_path: Path, text: str) -> None:
    """更新指定圖片的 .txt 文字檔；僅當該圖片為最新一張擷圖時才同步更新 latest.txt。"""
    normalized_text = (text or "").replace("\r\n", "\n").strip()
    png = txt_path.with_suffix(".png")
    if not png.is_file():
        raise FileNotFoundError("擷圖已移動或清理，請重新整理")
    owned = _owned(png)
    _atomic_text(txt_path, normalized_text)
    _pending.pop(txt_path, None)
    if owned:
        _record_owned(png)
    sync_latest_txt(txt_path.parent)


@_serialized
def prune_old_captures(temp_dir: Path, max_items: int = 100) -> int:
    if max_items <= 0 or not temp_dir.exists():
        return 0
    files = sorted((p for p in _list_capture_pngs(temp_dir) if _owned(p)),
                   key=_capture_order_key, reverse=True)
    removed = 0
    for png in files[max_items:]:
        if not _owned(png):
            continue
        try:
            # 主圖被鎖時，不要先把它的文字與可編輯圖層刪掉。
            png.unlink()
            removed += 1
            _pending.pop(png.with_suffix(".txt"), None)
            for part in (*_parts(png)[1:], _owner(png)):
                part.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("清理舊暫存檔 %s 失敗：%s", png, exc)
    if removed:
        sync_latest_txt(temp_dir)
    return removed


@_serialized
def list_recent_captures(temp_dir: Path, limit: int = 50) -> list[SavedCapture]:
    if not temp_dir.exists():
        return []

    png_files = sorted(_list_capture_pngs(temp_dir), key=_capture_order_key, reverse=True)
    results: list[SavedCapture] = []
    for png_path in png_files[: max(1, limit)]:
        txt_path = png_path.with_suffix(".txt")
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


# ---------------- 重複上次框選範圍 ----------------
LAST_REGION_FILE = "last_region.json"


def save_last_region(temp_dir: Path, region: tuple[int, int, int, int]) -> None:
    """記住最後一次暫存的擷圖範圍（虛擬桌面實體像素 left, top, right, bottom），重新啟動後仍可重複使用。"""
    try:
        _atomic_text(_layers_dir(temp_dir) / LAST_REGION_FILE,
                     json.dumps({"region": [int(v) for v in region]}))
    except OSError as exc:
        logger.warning("記錄上次框選範圍失敗：%s", exc)


def load_last_region(temp_dir: Path) -> tuple[int, int, int, int] | None:
    path = temp_dir / LAYERS_SUBDIR / LAST_REGION_FILE
    try:
        values = json.loads(path.read_text(encoding="utf-8"))["region"]
        l, t, r, b = (int(v) for v in values)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("讀取上次框選範圍失敗：%s", exc)
        return None
    if r - l < 10 or b - t < 10:
        return None
    return l, t, r, b
