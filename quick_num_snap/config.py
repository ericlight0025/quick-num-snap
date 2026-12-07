from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path

from .logging_utils import get_logger


logger = get_logger("config")
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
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
    ocr_enabled: bool = True
    ocr_upscale_min_height: int = 720
    ocr_timeout_sec: float = 6.0

    def resolved_temp_dir(self, base_dir: Path | None = None) -> Path:
        root = base_dir or PACKAGE_ROOT
        p = Path(self.temp_dir)
        if not p.is_absolute():
            p = (root / p).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def to_dict(self) -> dict:
        return asdict(self)


def load_config(config_path: Path | None = None) -> AppConfig:
    target = config_path or DEFAULT_CONFIG_PATH
    if not target.exists():
        return AppConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        valid_keys = AppConfig.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return AppConfig(**filtered)
    except Exception as exc:
        logger.warning("讀取設定檔 %s 失敗，改用預設設定：%s", target, exc)
        return AppConfig()
