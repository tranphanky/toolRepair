"""System Tray Manager using pystray + Pillow for ultra-lightweight 1-Click enterprise access."""

from __future__ import annotations

import threading
from typing import Callable

import pystray

from assets.generate_icon import draw_app_icon
from core.logger import get_logger

logger = get_logger("TrayManager")

STATUS_COLORS: dict[str, tuple[int, int, int] | None] = {
    "ok": (34, 197, 94),       # Emerald green
    "working": (245, 158, 11), # Amber
    "error": (239, 68, 68),    # Rose red
    "idle": None,
}


class TrayManager:
    """Manages the Windows Taskbar System Tray icon, 1-Click enterprise menu, and toast notifications."""

    def __init__(
        self,
        on_quick_autofix: Callable[[], None],
        on_ai_capture_fix: Callable[[], None],
        on_office_fix: Callable[[], None],
        on_printer_doctor: Callable[[], None],
        on_system_network_fix: Callable[[], None],
        on_open_dashboard: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_quick_autofix = on_quick_autofix
        self._on_ai_capture_fix = on_ai_capture_fix
        self._on_office_fix = on_office_fix
        self._on_printer_doctor = on_printer_doctor
        self._on_system_network_fix = on_system_network_fix
        self._on_open_dashboard = on_open_dashboard
        self._on_quit = on_quit

        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None
        self._status = "ok"

        # Pre-render tiny 64x64 tray icons (~16KB each) for instant status updates
        self._icons = {
            state: draw_app_icon(64, status_color=color)
            for state, color in STATUS_COLORS.items()
        }

    def _build_menu(self) -> pystray.Menu:
        """Create the clean Vietnamese 1-Click System Tray context menu."""
        return pystray.Menu(
            pystray.MenuItem(
                "⚡ Quét sâu & Sửa lỗi nhanh (1-Click Auto-Fix)",
                lambda _icon, _item: self._on_quick_autofix(),
            ),
            pystray.MenuItem(
                "🤖 AI Chẩn đoán & Sửa lỗi (Nhập mô tả / Chụp màn hình)",
                lambda _icon, _item: self._on_ai_capture_fix(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "📊 Sửa lỗi Office & File Excel/Word",
                lambda _icon, _item: self._on_office_fix(),
            ),
            pystray.MenuItem(
                "🖨️ Sửa lỗi Máy in chuyên sâu (Printer Doctor)",
                lambda _icon, _item: self._on_printer_doctor(),
            ),
            pystray.MenuItem(
                "🛠️ Sửa lỗi Hệ thống, Mạng & Proxy",
                lambda _icon, _item: self._on_system_network_fix(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "🖥️ Mở Bảng điều khiển (Dashboard)",
                lambda _icon, _item: self._on_open_dashboard(),
                default=True,
            ),
            pystray.MenuItem(
                "❌ Thoát",
                lambda _icon, _item: self._on_quit(),
            ),
        )

    def start(self) -> None:
        """Launch the System Tray icon on a dedicated background thread (keeps Tk on main thread)."""
        self._icon = pystray.Icon(
            name="WinAutoFixAI",
            icon=self._icons["ok"],
            title="WinAutoFix AI Enterprise — Đang bảo vệ Windows (Chuột phải để thao tác)",
            menu=self._build_menu(),
        )
        self._thread = threading.Thread(
            target=self._icon.run,
            name="WinAutoFix-Tray",
            daemon=True,
        )
        self._thread.start()
        logger.info("Đã hiển thị biểu tượng WinAutoFix AI ở khay hệ thống (System Tray).")

    def set_status(self, state: str, tooltip: str | None = None) -> None:
        """Update tray badge color (ok / working / error) and hover tooltip."""
        if not self._icon:
            return
        if state in self._icons and state != self._status:
            self._status = state
            try:
                self._icon.icon = self._icons[state]
            except Exception:
                pass
        if tooltip:
            try:
                self._icon.title = tooltip
            except Exception:
                pass

    def notify(self, title: str, message: str) -> None:
        """Show a native Windows balloon/toast notification from the System Tray."""
        if not self._icon:
            return
        try:
            self._icon.notify(message, title)
        except Exception as exc:
            logger.debug("Không thể hiện thông báo khay hệ thống: %s", exc)

    def stop(self) -> None:
        """Cleanly remove the System Tray icon."""
        if self._icon:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
