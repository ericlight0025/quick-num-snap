from __future__ import annotations

import json
import math
import tempfile
from dataclasses import dataclass, asdict
from pathlib import Path

from .app_paths import PACKAGE_ROOT
from .annotator import DEFAULT_STROKE_COLORS, HIGHLIGHTER_DEFAULT_HEX, PEN_DEFAULT_HEX, normalize_hex_color
from .logging_utils import get_logger


logger = get_logger("config")
DEFAULT_CONFIG_PATH = PACKAGE_ROOT / "config.json"


@dataclass
class AppConfig:
    temp_dir: str = "captures"
    max_temp_items: int = 100
    use_print_screen: bool = True
    backup_hotkey: str = ""
    show_window_on_start: bool = False
    open_editor_after_capture: bool = True
    default_scale: float = 1.0
    badge_color: str = "#E53935"
    # 編輯視窗上次選的畫筆顏色；擷圖畫面固定使用預設的紅與黃。
    pen_color: str = PEN_DEFAULT_HEX
    highlighter_color: str = HIGHLIGHTER_DEFAULT_HEX
    ocr_enabled: bool = True
    ocr_upscale_min_height: int = 720
    ocr_timeout_sec: float = 6.0
    # 額外擷圖方式（系統匣選單一定有）。熱鍵預設不綁定，避免搶走其他軟體的快捷鍵；
    # 需要時在 config.json 填入例如 "Ctrl+Alt+W"、"F9"。
    window_hotkey: str = ""
    screen_hotkey: str = ""
    repeat_region_hotkey: str = ""
    delay_hotkey: str = ""
    capture_delay_sec: int = 3

    def command_hotkeys(self) -> dict[str, str]:
        return {
            "capture_window": self.window_hotkey,
            "capture_screen": self.screen_hotkey,
            "capture_repeat": self.repeat_region_hotkey,
            "capture_delay": self.delay_hotkey,
        }

    def stroke_colors(self) -> dict[str, str]:
        """畫筆顏色；設定檔填了無效的值時改用預設色。"""
        return {kind: normalize_hex_color(getattr(self, f"{kind}_color")) or default
                for kind, default in DEFAULT_STROKE_COLORS.items()}

    def delay_seconds(self) -> int:
        try:
            return max(1, min(60, int(self.capture_delay_sec)))
        except (TypeError, ValueError):
            return 3

    def resolved_temp_dir(self, base_dir: Path | None = None) -> Path:
        root = base_dir or PACKAGE_ROOT
        p = Path(self.temp_dir)
        if not p.is_absolute():
            p = (root / p).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def to_dict(self) -> dict:
        return asdict(self)


def _valid_value(value: object, default: object) -> object | None:
    """型別正確就回傳可用的值，否則回傳 None。寫成字串的數字（例如 "50"）照數字使用。"""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else None
    if isinstance(default, str):
        return value if isinstance(value, str) else None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
        if not math.isfinite(number):
            return None
        return number if isinstance(default, float) else int(number)
    except (ValueError, OverflowError):
        return None


def load_config(config_path: Path | None = None) -> AppConfig:
    target = config_path or DEFAULT_CONFIG_PATH
    if not target.exists():
        return AppConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        filtered = {}
        for key, default in AppConfig().to_dict().items():
            if key not in raw:
                continue
            value = _valid_value(raw[key], default)
            if value is None:
                logger.warning("設定檔的 %s 不是有效的值，改用預設值 %r", key, default)
            else:
                filtered[key] = value
        return AppConfig(**filtered)
    except Exception as exc:
        logger.warning("讀取設定檔 %s 失敗，改用預設設定：%s", target, exc)
        return AppConfig()


HOTKEY_FIELDS = ("backup_hotkey", "window_hotkey", "screen_hotkey", "repeat_region_hotkey", "delay_hotkey")


def save_config(config: AppConfig, config_path: Path | None = None, *, only: tuple[str, ...] | None = None) -> Path:
    """寫回 config.json：只更新程式認得的欄位，使用者自己加的其他欄位原樣保留；先寫暫存檔再取代，失敗時原檔仍在。

    only：只寫入這些欄位，不動檔案裡的其他設定；原檔無法讀取時拋出例外，不覆寫。
    """
    target = config_path or DEFAULT_CONFIG_PATH
    data: dict = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError) as exc:
            if only is not None:
                raise
            logger.warning("原本的設定檔 %s 無法讀取，將以目前設定覆寫：%s", target, exc)
    data.update({k: v for k, v in config.to_dict().items() if only is None or k in only})
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, delete=False, suffix=".tmp") as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target
