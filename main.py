"""WinAutoFix AI — Entry point & main application controller.

Runs a hidden CustomTkinter event loop on the main thread (guaranteeing 100%
thread-safe UI dialogs on Windows) while pystray and the lightweight background
monitor run on daemon threads. Dashboard widgets are created lazily on first
open to keep idle background memory usage under 50MB.
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from typing import Callable

import customtkinter as ctk

from core.ai_engine import AIEngine
from core.config_manager import ConfigManager
from core.logger import get_logger, setup_logging
from core.model_manager import ModelManager
from core.monitor import BackgroundMonitor
from core.printer_fix import HardwareErrorMatch, PrinterDoctor
from core.safety import SafetyLevel
from core.system_fix import SystemRepair
from core.system_utils import SingleInstanceLock, elevate_as_admin, enable_dpi_awareness, is_admin
from tray_manager import TrayManager
from ui.dashboard import DashboardWindow
from ui.dialogs import DiagnosisPopup, ProgressDialog, TwoStepConfirmDialog


class WinAutoFixApp:
    """Main application orchestrating System Tray, Dashboard, AI Engine, and Repair modules."""

    def __init__(self, start_minimized: bool = True) -> None:
        setup_logging()
        self.logger = get_logger("App")
        self.config = ConfigManager()

        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._busy_lock = threading.Lock()
        self._running = True
        self._dashboard: DashboardWindow | None = None

        self._printer_doctor = PrinterDoctor()
        self._system_repair = SystemRepair()
        self._model_manager = ModelManager(self.config)
        self._ai_engine = AIEngine(self.config, model_manager=self._model_manager)

        # Configure CustomTkinter theme & hidden lightweight root window
        ctk.set_appearance_mode(self.config.get("theme", "dark"))
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title("WinAutoFix AI")
        self.root.withdraw()

        # System Tray
        self.tray = TrayManager(
            on_quick_autofix=self.trigger_quick_autofix,
            on_ai_capture_fix=self.trigger_ai_capture_fix,
            on_printer_doctor=self.trigger_printer_doctor,
            on_system_network_fix=self.trigger_system_network_fix,
            on_open_dashboard=self.trigger_open_dashboard,
            on_quit=self.trigger_quit,
        )

        # Background Monitor
        self.monitor = BackgroundMonitor(
            config=self.config,
            on_notify=self.tray.notify,
            on_status_change=self.tray.set_status,
            on_hardware_alert=self._handle_monitor_hardware_alert,
        )

        self._start_minimized = start_minimized

    # ------------------------------------------------------------------
    # Thread-Safe UI Dispatch
    # ------------------------------------------------------------------

    def post_ui(self, fn: Callable[[], None]) -> None:
        """Schedule a callable to run safely on the Tk main thread."""
        self._ui_queue.put(fn)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:
                self.logger.error("Lỗi xử lý tác vụ giao diện: %s", exc)

        if self._running:
            self.root.after(120, self._drain_ui_queue)

    def _request_two_step_confirmation(self, command: str, reason: str) -> bool:
        """Block the calling worker thread while showing a 2-step confirmation dialog on the UI thread."""
        done = threading.Event()
        holder = {"approved": False}

        def _show() -> None:
            TwoStepConfirmDialog(self.root, command, reason, holder, done)

        self.post_ui(_show)
        done.wait()
        return holder["approved"]

    # ------------------------------------------------------------------
    # Tray & Dashboard Action Triggers
    # ------------------------------------------------------------------

    def trigger_open_dashboard(self, tab: str | None = None) -> None:
        def _open() -> None:
            if self._dashboard is None or not self._dashboard.winfo_exists():
                self._dashboard = DashboardWindow(
                    master=self.root,
                    config=self.config,
                    model_manager=self._model_manager,
                    on_quick_autofix=self.trigger_quick_autofix,
                    on_ai_capture_fix=self.trigger_ai_capture_fix,
                    on_printer_doctor=self.trigger_printer_doctor,
                    on_system_network_fix=self.trigger_system_network_fix,
                    on_quit_app=self.trigger_quit,
                )
            self._dashboard.show_window(tab=tab)

        self.post_ui(_open)

    def trigger_quick_autofix(self) -> None:
        """1-Click Quick Scan & Auto-Fix (Spooler, Network, Event Viewer, Temp, Processes)."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ sửa lỗi đang chạy, vui lòng đợi xong.")
            return

        self.tray.set_status("working", "WinAutoFix AI — Đang Quét & Sửa lỗi nhanh...")
        progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
        ready = threading.Event()

        def _open_progress() -> None:
            progress_holder["dlg"] = ProgressDialog(
                self.root,
                "⚡ Quét & Sửa lỗi nhanh (1-Click Auto-Fix)",
                "Đang khởi chạy quy trình kiểm tra toàn diện...",
            )
            ready.set()

        self.post_ui(_open_progress)

        def _worker() -> None:
            try:
                ready.wait(timeout=3.0)
                dlg = progress_holder["dlg"]
                report = self._system_repair.run_quick_autofix(
                    progress_cb=(dlg.update_progress if dlg else None)
                )
                if dlg:
                    dlg.close_safe()

                manual_steps: list[str] = []
                category = "software"
                if report.printer_report and report.printer_report.hardware_errors:
                    hw = report.printer_report.hardware_errors[0]
                    category = "hardware"
                    manual_steps = hw.manual_steps

                self.tray.set_status(
                    "ok" if report.success else "error",
                    "WinAutoFix AI — Đang bảo vệ Windows",
                )
                self.tray.notify("WinAutoFix AI — Hoàn tất Quét nhanh", report.summary)

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title="Kết quả Quét & Sửa lỗi nhanh (1-Click Auto-Fix)",
                        category=category,
                        root_cause=report.summary,
                        actions=report.actions_taken,
                        warnings=report.warnings,
                        manual_steps=manual_steps,
                    )
                )
            finally:
                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()
                self._busy_lock.release()

        threading.Thread(target=_worker, name="QuickAutoFix-Worker", daemon=True).start()

    def trigger_ai_capture_fix(self) -> None:
        """Capture active error window -> Gemini 2.5 Flash Vision -> Safe Auto-Fix / Guidance."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ AI/sửa lỗi khác đang chạy.")
            return

        self.tray.set_status("working", "WinAutoFix AI — AI đang chụp & phân tích lỗi...")

        # Hide Dashboard briefly if it's currently open so we capture the user's error window cleanly!
        def _hide_own_dashboard() -> None:
            if self._dashboard is not None and self._dashboard.winfo_exists():
                if str(self._dashboard.state()) != "withdrawn":
                    self._dashboard.withdraw()

        self.post_ui(_hide_own_dashboard)

        def _worker() -> None:
            progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
            try:
                # Short delay so tray menu / dashboard disappears completely before screenshot
                time.sleep(0.45)

                # Capture screen first BEFORE popping up progress window so screenshot stays clean
                dlg_ready = threading.Event()

                def _on_progress(pct: int, msg: str) -> None:
                    if pct >= 25 and progress_holder["dlg"] is None:
                        def _spawn() -> None:
                            progress_holder["dlg"] = ProgressDialog(
                                self.root,
                                "🤖 AI Chụp & Chẩn đoán lỗi màn hình",
                                msg,
                            )
                            dlg_ready.set()

                        self.post_ui(_spawn)
                        dlg_ready.wait(timeout=2.0)
                    if progress_holder["dlg"]:
                        progress_holder["dlg"].update_progress(pct, msg)

                result = self._ai_engine.analyze_screen_and_fix(
                    confirm_callback=self._request_two_step_confirmation,
                    progress_cb=_on_progress,
                )

                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()

                # Format action summaries & warnings for beginner-friendly Popup
                actions_display: list[str] = list(result.extra_notes)
                warnings_display: list[str] = []

                for rec in result.execution_records:
                    if rec.safety_level == SafetyLevel.BLOCKED:
                        warnings_display.append(
                            f"🛡️ Đã CHẶN lệnh nguy hiểm: `{rec.command}` ({rec.safety_reason})"
                        )
                    elif rec.executed and rec.success:
                        actions_display.append(f"✅ Đã chạy: `{rec.command}`")
                    elif rec.executed and not rec.success:
                        warnings_display.append(
                            f"⚠️ Lệnh gặp lỗi: `{rec.command}` — {rec.output[:140]}"
                        )
                    else:
                        warnings_display.append(
                            f"⏭️ Chưa chạy (người dùng hủy): `{rec.command}`"
                        )

                self.tray.set_status("ok", "WinAutoFix AI — Đang bảo vệ Windows")
                self.tray.notify("WinAutoFix AI — Đã phân tích xong", result.error_name)

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title=result.error_name,
                        category=result.category,
                        root_cause=result.root_cause,
                        actions=actions_display,
                        manual_steps=result.manual_steps,
                        warnings=warnings_display,
                        screenshot_image=result.screenshot_image,
                    )
                )
            finally:
                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()
                self._busy_lock.release()

        threading.Thread(target=_worker, name="AIVision-Worker", daemon=True).start()

    def trigger_printer_doctor(self) -> None:
        """1-Click Deep Printer Repair (Spooler, stuck queue, USB/WSD/TCP-IP ports, hardware alerts)."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ sửa lỗi đang chạy.")
            return

        self.tray.set_status("working", "WinAutoFix AI — Đang sửa lỗi máy in (Printer Doctor)...")
        progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
        ready = threading.Event()

        def _open() -> None:
            progress_holder["dlg"] = ProgressDialog(
                self.root,
                "🖨️ Printer Doctor — Sửa lỗi Máy in chuyên sâu",
                "Đang kiểm tra Print Spooler và các máy in đang kết nối...",
            )
            ready.set()

        self.post_ui(_open)

        def _worker() -> None:
            try:
                ready.wait(timeout=3.0)
                dlg = progress_holder["dlg"]
                report = self._printer_doctor.auto_fix_printers(
                    progress_cb=(dlg.update_progress if dlg else None)
                )
                if dlg:
                    dlg.close_safe()

                manual_steps: list[str] = []
                warnings: list[str] = []
                category = "printer"
                title = "Kết quả Sửa lỗi Máy in (Printer Doctor)"
                root_cause = report.summary

                if report.hardware_errors:
                    hw = report.hardware_errors[0]
                    category = "hardware"
                    title = hw.title
                    root_cause = hw.root_cause
                    manual_steps = hw.manual_steps
                    warnings.append(
                        "Đây là lỗi PHẦN CỨNG máy in — WinAutoFix AI đã tự động hủy lệnh in bị kẹt. "
                        "Vui lòng làm theo các bước thao tác vật lý bên dưới."
                    )

                self.tray.set_status("ok" if report.success else "error", "WinAutoFix AI — Đang bảo vệ Windows")
                self.tray.notify("Printer Doctor", report.summary)

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title=title,
                        category=category,
                        root_cause=root_cause,
                        actions=report.actions_taken,
                        manual_steps=manual_steps,
                        warnings=warnings,
                    )
                )
            finally:
                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()
                self._busy_lock.release()

        threading.Thread(target=_worker, name="PrinterDoctor-Worker", daemon=True).start()

    def trigger_system_network_fix(self) -> None:
        """1-Click System & Network Repair (DNS/Winsock/IP reset, Temp cleanup, Event Viewer check)."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ sửa lỗi đang chạy.")
            return

        self.tray.set_status("working", "WinAutoFix AI — Đang sửa lỗi Hệ thống & Mạng...")
        progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
        ready = threading.Event()

        def _open() -> None:
            progress_holder["dlg"] = ProgressDialog(
                self.root,
                "🛠️ Sửa lỗi Hệ thống & Mạng (Windows/Network)",
                "Đang bắt đầu tối ưu mạng, dọn rác và kiểm tra hệ thống...",
            )
            ready.set()

        self.post_ui(_open)

        def _worker() -> None:
            try:
                ready.wait(timeout=3.0)
                dlg = progress_holder["dlg"]
                actions: list[str] = []
                warnings: list[str] = []

                if dlg:
                    dlg.update_progress(20, "Đang Reset Mạng & làm mới DNS (FlushDNS, Winsock, IP)...")
                net_res = self._system_repair.reset_network_and_dns()
                actions.append(net_res.summary)
                actions.extend(net_res.details)

                if dlg:
                    dlg.update_progress(55, "Đang dọn dẹp tệp tin tạm (%TEMP%, Windows\\Temp, Prefetch)...")
                temp_res = self._system_repair.clean_temp_files()
                actions.append(temp_res.summary)

                if dlg:
                    dlg.update_progress(80, "Đang kiểm tra Event Viewer (15 phút) và tài nguyên hệ thống...")
                events = self._system_repair.get_recent_event_errors(minutes=15, max_events=10)
                ev_summary = self._system_repair.summarize_event_errors(events)
                if events:
                    warnings.append(ev_summary)
                else:
                    actions.append(ev_summary)

                alert = self._system_repair.check_high_resource_processes()
                if alert.hung_processes:
                    hung_names = ", ".join(p["name"] for p in alert.hung_processes)
                    warnings.append(f"Phát hiện ứng dụng bị đơ: {hung_names}")
                    if any(p["name"].lower() == "explorer" for p in alert.hung_processes):
                        exp_res = self._system_repair.restart_explorer()
                        actions.append(exp_res.summary)

                if dlg:
                    dlg.update_progress(100, "Hoàn tất Sửa lỗi Hệ thống & Mạng!")
                    dlg.close_safe()

                self.tray.set_status("ok", "WinAutoFix AI — Đang bảo vệ Windows")
                self.tray.notify("WinAutoFix AI", "Đã hoàn tất Reset Mạng, dọn file tạm và kiểm tra hệ thống.")

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title="Hoàn tất Sửa lỗi Hệ thống & Mạng",
                        category="network",
                        root_cause=(
                            "Đã hoàn thành làm mới cấu hình mạng/DNS, dọn dẹp tệp tạm và kiểm tra Event Viewer. "
                            "Nếu muốn quét sâu tệp lõi Windows (SFC / DISM), hãy mở Dashboard -> Công cụ Sửa lỗi."
                        ),
                        actions=actions,
                        warnings=warnings,
                    )
                )
            finally:
                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()
                self._busy_lock.release()

        threading.Thread(target=_worker, name="SystemNetFix-Worker", daemon=True).start()

    def _handle_monitor_hardware_alert(self, hw: HardwareErrorMatch) -> None:
        """Display immediate Vietnamese physical guidance popup when monitor catches a hardware error."""
        self.tray.notify("Cảnh báo lỗi phần cứng máy in!", hw.title)
        self.post_ui(
            lambda: DiagnosisPopup(
                self.root,
                title=hw.title,
                category="hardware",
                root_cause=hw.root_cause,
                actions=["Đã tự động hủy lệnh in bị kẹt trong Print Spooler."],
                manual_steps=hw.manual_steps,
            )
        )

    def trigger_quit(self) -> None:
        """Shut down monitor, system tray, and Tk mainloop cleanly."""
        self.logger.info("Đang thoát WinAutoFix AI theo yêu cầu người dùng...")
        self._running = False
        self.monitor.stop()
        self.tray.stop()

        def _shutdown_tk() -> None:
            try:
                if self._dashboard and self._dashboard.winfo_exists():
                    self._dashboard.destroy()
            except Exception:
                pass
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass

        self.post_ui(_shutdown_tk)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def run(self) -> None:
        self.logger.info(
            "Khởi chạy WinAutoFix AI v%s (Admin=%s, Minimized=%s).",
            self.config.get("version", "1.0.0"),
            is_admin(),
            self._start_minimized,
        )
        self.tray.start()
        self.monitor.start()

        if not self._start_minimized:
            self.trigger_open_dashboard()
        else:
            self.tray.notify(
                "WinAutoFix AI đang chạy ngầm",
                "Chuột phải vào biểu tượng ở khay hệ thống để Quét nhanh hoặc AI Chẩn đoán lỗi.",
            )

        self.root.after(120, self._drain_ui_queue)
        self.root.mainloop()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WinAutoFix AI — Tự động chẩn đoán & sửa lỗi Windows")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Khởi chạy ẩn trực tiếp xuống khay hệ thống (System Tray).",
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="Mở sẵn Bảng điều khiển (Dashboard) ngay khi khởi chạy.",
    )
    parser.add_argument(
        "--no-uac",
        action="store_true",
        help="Không tự động yêu cầu nâng quyền Administrator (UAC) lúc khởi động.",
    )
    return parser.parse_args(argv)


def main() -> int:
    enable_dpi_awareness()
    args = parse_args()

    # Automatically request UAC elevation on Windows so Spooler/SFC/DISM/Netsh work seamlessly
    if sys.platform == "win32" and not args.no_uac and not is_admin():
        if elevate_as_admin():
            return 0

    lock = SingleInstanceLock()
    if not lock.acquire():
        # Another instance is already running in the tray
        return 0

    try:
        start_minimized = True if args.minimized else (not args.dashboard)
        app = WinAutoFixApp(start_minimized=start_minimized)
        app.run()
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
