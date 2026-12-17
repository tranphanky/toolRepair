"""Centralized thread-safe logging for WinAutoFix AI.

Writes structured Vietnamese & English audit entries to ``logs/autofix.log``
using the required ``dd/MM/yyyy HH:mm:ss`` timestamp format.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from typing import Callable

LOG_DATE_FORMAT = "%d/%m/%Y %H:%M:%S"
LOG_LINE_FORMAT = "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s"


def get_app_dir() -> Path:
    """Return writable base directory (works both from source and PyInstaller .exe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_dir() -> Path:
    """Return bundled read-only resource directory (supports PyInstaller _MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def get_log_file_path() -> Path:
    """Return path to ``logs/autofix.log`` and ensure its parent folder exists."""
    log_dir = get_app_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "autofix.log"


class _CallbackHandler(logging.Handler):
    """Forwards formatted log lines to subscribed UI listeners."""

    def __init__(self) -> None:
        super().__init__()
        self._listeners: list[Callable[[str], None]] = []
        self._lock = Lock()

    def subscribe(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            return
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(msg)
            except Exception:
                pass


_init_lock = Lock()
_initialized = False
_callback_handler = _CallbackHandler()


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Initialize root application logger writing to ``logs/autofix.log``."""
    global _initialized
    with _init_lock:
        root_logger = logging.getLogger("WinAutoFix")
        if _initialized:
            return root_logger

        root_logger.setLevel(level)
        root_logger.propagate = False

        formatter = logging.Formatter(fmt=LOG_LINE_FORMAT, datefmt=LOG_DATE_FORMAT)

        log_path = get_log_file_path()
        file_handler = RotatingFileHandler(
            filename=str(log_path),
            maxBytes=5 * 1024 * 1024,  # 5 MB per file
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(level)
        root_logger.addHandler(file_handler)

        _callback_handler.setFormatter(formatter)
        _callback_handler.setLevel(level)
        root_logger.addHandler(_callback_handler)

        _initialized = True
        return root_logger


def get_logger(module_name: str) -> logging.Logger:
    """Return a child logger under the WinAutoFix namespace."""
    setup_logging()
    return logging.getLogger(f"WinAutoFix.{module_name}")


def subscribe_log_stream(callback: Callable[[str], None]) -> None:
    """Subscribe a UI callback to receive live log lines."""
    setup_logging()
    _callback_handler.subscribe(callback)


def unsubscribe_log_stream(callback: Callable[[str], None]) -> None:
    """Unsubscribe a previously registered UI callback."""
    _callback_handler.unsubscribe(callback)


def read_log_entries(max_lines: int = 500) -> list[str]:
    """Read the last ``max_lines`` lines from ``logs/autofix.log``."""
    log_path = get_log_file_path()
    if not log_path.exists():
        return []
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        return [line.rstrip("\r\n") for line in lines[-max_lines:]]
    except OSError:
        return []


def clear_log_file() -> bool:
    """Truncate ``logs/autofix.log`` cleanly."""
    log_path = get_log_file_path()
    try:
        with log_path.open("w", encoding="utf-8") as fh:
            fh.write("")
        get_logger("Logger").info("Người dùng đã xóa lịch sử nhật ký.")
        return True
    except OSError:
        return False
