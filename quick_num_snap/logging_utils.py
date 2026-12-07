from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import traceback
from types import TracebackType


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = PACKAGE_ROOT / "logs"
LOGGER_NAME = "quick_num_snap"

_configured = False


def get_logger(name: str | None = None) -> logging.Logger:
    full_name = f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME
    return logging.getLogger(full_name)


def setup_logging(log_dir: Path | None = None, level: int = logging.INFO) -> Path:
    """初始化滾動檔案日誌與全域未捕捉例外紀錄（解決 pythonw 無主控台難以除錯的問題）。"""
    global _configured
    target_dir = log_dir or DEFAULT_LOG_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "quick_num_snap.log"

    root_logger = logging.getLogger(LOGGER_NAME)
    if not _configured:
        root_logger.setLevel(level)
        root_logger.propagate = False

        handler = RotatingFileHandler(
            log_file,
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)

        def _excepthook(
            exc_type: type[BaseException],
            exc_value: BaseException,
            exc_tb: TracebackType | None,
        ) -> None:
            if issubclass(exc_type, KeyboardInterrupt):
                return
            tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            root_logger.error("Uncaught exception:\n%s", tb_text)

        sys.excepthook = _excepthook
        _configured = True

    return log_file


def shutdown_logging() -> None:
    global _configured
    root_logger = logging.getLogger(LOGGER_NAME)
    for handler in list(root_logger.handlers):
        try:
            handler.flush()
            handler.close()
        except Exception:
            pass
        root_logger.removeHandler(handler)
    _configured = False
