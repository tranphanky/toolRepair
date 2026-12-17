"""Secure local configuration manager and Windows startup registry integration.

Stores the Gemini API key encrypted with Windows DPAPI (``CryptProtectData`` /
``CryptUnprotectData``) tied to the current Windows user account. Falls back to
reversible local obfuscation only on non-Windows environments (e.g. unit tests).
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from pathlib import Path
from threading import RLock
from typing import Any

from core.logger import get_app_dir, get_logger

logger = get_logger("Config")

STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APP_NAME = "WinAutoFixAI"

DEFAULT_CONFIG: dict[str, Any] = {
    "app_name": "WinAutoFix AI",
    "version": "2.0.0",
    "gemini_api_key_encrypted": "",
    "model_selection_mode": "auto_balanced",
    "gemini_model": "gemini-3.5-flash-lite",
    "auto_model_fallback": True,
    "synced_model_ids": {},
    "model_daily_usage": {},
    "auto_start": False,
    "background_monitoring": True,
    "monitor_interval_seconds": 60,
    "cpu_alert_threshold": 90,
    "ram_alert_threshold": 90,
    "theme": "dark",
    "language": "vi",
    "capture_mode": "active_window",
    "notify_on_auto_fix": True,
}


# ---------------------------------------------------------------------------
# DPAPI Encryption Helpers (Windows user-scoped local secret protection)
# ---------------------------------------------------------------------------

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_ENTROPY_BYTES = b"WinAutoFixAI::GeminiKey::v1"


def _dpapi_protect(plaintext: str) -> str:
    """Encrypt string using Windows DPAPI and return prefixed base64 token."""
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")

    if sys.platform == "win32":
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32

            in_buf = ctypes.create_string_buffer(raw, len(raw))
            entropy_buf = ctypes.create_string_buffer(_ENTROPY_BYTES, len(_ENTROPY_BYTES))
            blob_in = _DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
            blob_entropy = _DATA_BLOB(
                len(_ENTROPY_BYTES), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char))
            )
            blob_out = _DATA_BLOB()

            # CRYPTPROTECT_UI_FORBIDDEN = 0x1
            ok = crypt32.CryptProtectData(
                ctypes.byref(blob_in),
                "WinAutoFixAI",
                ctypes.byref(blob_entropy),
                None,
                None,
                0x1,
                ctypes.byref(blob_out),
            )
            if ok:
                try:
                    encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                    return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
                finally:
                    kernel32.LocalFree(blob_out.pbData)
        except Exception as exc:
            logger.warning("Không thể dùng DPAPI để mã hóa key, chuyển sang mã hóa dự phòng: %s", exc)

    # Non-Windows / fallback reversible XOR + base64 (never stored as raw plaintext)
    obfuscated = bytes(b ^ _ENTROPY_BYTES[i % len(_ENTROPY_BYTES)] for i, b in enumerate(raw))
    return "obf:" + base64.b64encode(obfuscated).decode("ascii")


def _dpapi_unprotect(token: str) -> str:
    """Decrypt previously protected token back into plaintext string."""
    if not token:
        return ""

    if token.startswith("dpapi:"):
        if sys.platform != "win32":
            return ""
        try:
            encrypted = base64.b64decode(token[len("dpapi:"):])
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32

            in_buf = ctypes.create_string_buffer(encrypted, len(encrypted))
            entropy_buf = ctypes.create_string_buffer(_ENTROPY_BYTES, len(_ENTROPY_BYTES))
            blob_in = _DATA_BLOB(
                len(encrypted), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char))
            )
            blob_entropy = _DATA_BLOB(
                len(_ENTROPY_BYTES), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char))
            )
            blob_out = _DATA_BLOB()

            ok = crypt32.CryptUnprotectData(
                ctypes.byref(blob_in),
                None,
                ctypes.byref(blob_entropy),
                None,
                None,
                0x1,
                ctypes.byref(blob_out),
            )
            if ok:
                try:
                    decrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                    return decrypted.decode("utf-8")
                finally:
                    kernel32.LocalFree(blob_out.pbData)
        except Exception as exc:
            logger.error("Giải mã DPAPI API Key thất bại: %s", exc)
            return ""

    if token.startswith("obf:"):
        try:
            obfuscated = base64.b64decode(token[len("obf:"):])
            raw = bytes(
                b ^ _ENTROPY_BYTES[i % len(_ENTROPY_BYTES)] for i, b in enumerate(obfuscated)
            )
            return raw.decode("utf-8")
        except Exception:
            return ""

    # Legacy plaintext fallback if user manually edited config.json
    return token.strip()


# ---------------------------------------------------------------------------
# Config Manager
# ---------------------------------------------------------------------------

class ConfigManager:
    """Thread-safe manager for ``config.json``, encrypted API key, and Windows autostart."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._lock = RLock()
        self.config_path = config_path or (get_app_dir() / "config.json")
        self._data: dict[str, Any] = dict(DEFAULT_CONFIG)
        self.load()

    def load(self) -> dict[str, Any]:
        """Load configuration from disk, merging with defaults."""
        with self._lock:
            merged = dict(DEFAULT_CONFIG)
            if self.config_path.exists():
                try:
                    raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        merged.update(raw)
                except Exception as exc:
                    logger.warning("Không đọc được config.json (%s), dùng mặc định.", exc)
            self._data = merged
            return dict(self._data)

    def save(self) -> bool:
        """Atomically persist configuration to disk."""
        with self._lock:
            try:
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self.config_path.with_suffix(".json.tmp")
                tmp_path.write_text(
                    json.dumps(self._data, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                tmp_path.replace(self.config_path)
                return True
            except OSError as exc:
                logger.error("Lỗi khi lưu config.json: %s", exc)
                return False

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any, persist: bool = True) -> None:
        with self._lock:
            self._data[key] = value
            if persist:
                self.save()

    def get_api_key(self) -> str:
        """Return decrypted Gemini API key (or GEMINI_API_KEY env var if unset)."""
        with self._lock:
            token = str(self._data.get("gemini_api_key_encrypted", "")).strip()
        if token:
            decrypted = _dpapi_unprotect(token)
            if decrypted:
                return decrypted
        return os.environ.get("GEMINI_API_KEY", "").strip()

    def set_api_key(self, raw_key: str) -> bool:
        """Encrypt and save Gemini API key locally."""
        cleaned = raw_key.strip()
        encrypted = _dpapi_protect(cleaned) if cleaned else ""
        with self._lock:
            self._data["gemini_api_key_encrypted"] = encrypted
            ok = self.save()
        if ok:
            logger.info("Đã cập nhật Gemini API Key (mã hóa bảo mật cục bộ).")
        return ok

    # ------------------------------------------------------------------
    # Windows Startup Registry (HKCU\...\Run)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_startup_command() -> str:
        """Return the command line registered in HKCU\\...\\Run."""
        if getattr(sys, "frozen", False):
            return f'"{Path(sys.executable).resolve()}" --minimized'
        pythonw = Path(sys.executable).resolve().with_name("pythonw.exe")
        exe = pythonw if pythonw.exists() else Path(sys.executable).resolve()
        main_script = (get_app_dir() / "main.py").resolve()
        return f'"{exe}" "{main_script}" --minimized'

    def is_auto_start_enabled(self) -> bool:
        """Check whether WinAutoFix AI is registered in Windows startup."""
        if sys.platform != "win32":
            return bool(self.get("auto_start", False))
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, STARTUP_APP_NAME)
                return bool(value)
        except OSError:
            return False

    def set_auto_start(self, enabled: bool) -> tuple[bool, str]:
        """Enable or disable automatic startup with Windows via HKCU Registry Run."""
        self.set("auto_start", bool(enabled), persist=True)
        if sys.platform != "win32":
            return True, "Đã lưu tùy chọn tự khởi động (chỉ áp dụng Registry trên Windows)."
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                STARTUP_REG_PATH,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                if enabled:
                    cmd = self._build_startup_command()
                    winreg.SetValueEx(key, STARTUP_APP_NAME, 0, winreg.REG_SZ, cmd)
                    logger.info("Đã bật Tự khởi động cùng Windows (Registry Run).")
                    return True, "Đã bật Tự khởi động cùng Windows."
                try:
                    winreg.DeleteValue(key, STARTUP_APP_NAME)
                except FileNotFoundError:
                    pass
                logger.info("Đã tắt Tự khởi động cùng Windows.")
                return True, "Đã tắt Tự khởi động cùng Windows."
        except OSError as exc:
            logger.error("Không thể cập nhật Registry tự khởi động: %s", exc)
            return False, f"Lỗi cập nhật Registry: {exc}"
