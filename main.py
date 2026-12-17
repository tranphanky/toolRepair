"""WinAutoFix AI Enterprise — Entry point & main application controller.

Runs a hidden CustomTkinter event loop on the main thread (guaranteeing 100%
thread-safe UI dialogs on Windows) while pystray and the lightweight background
monitor run on daemon threads. Dashboard widgets are created lazily on first
open so background idle footprint stays ultra-light.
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
from core.enterprise_fix import EnterpriseRepair
from core.logger import get_logger, setup_logging
from core.model_manager import ModelManager
from core.monitor import BackgroundMonitor
from core.printer_fix import HardwareErrorMatch, PrinterDoctor
from core.safety import SafetyLevel
from core.system_fix import SystemRepair
from core.system_utils import SingleInstanceLock, elevate_as_admin, enable_dpi_awareness, is_admin
from tray_manager import TrayManager
from ui.dashboard import DashboardWindow
from ui.dialogs import (
    AIScanRequestDialog,
    DiagnosisPopup,
    ProgressDialog,
    TwoStepConfirmDialog,
)


class WinAutoFixApp:
    """Main application orchestrating System Tray, Enterprise Dashboard, AI Engine, and Repair modules."""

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
        self._enterprise_repair = EnterpriseRepair()
        self._model_manager = ModelManager(self.config)
        self._ai_engine = AIEngine(self.config, model_manager=self._model_manager)

        ctk.set_appearance_mode(self.config.get("theme", "dark"))
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title("WinAutoFix AI Enterprise")
        self.root.withdraw()

        # System Tray
        self.tray = TrayManager(
            on_quick_autofix=self.trigger_quick_autofix,
            on_ai_capture_fix=self.trigger_ai_capture_fix,
            on_office_fix=lambda: self.trigger_open_dashboard(tab="office"),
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
        """Ultra-Fast Parallel Enterprise Scan & Surgical Auto-Fix."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ sửa lỗi đang chạy, vui lòng đợi xong.")
            return

        self.tray.set_status("working", "WinAutoFix AI — Đang Quét sâu & Sửa lỗi nhanh...")
        progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
        ready = threading.Event()

        def _open_progress() -> None:
            progress_holder["dlg"] = ProgressDialog(
                self.root,
                "⚡ Quét sâu & Sửa lỗi nhanh (Enterprise 1-Click)",
                "Đang chạy song song 10 bộ kiểm tra hệ thống...",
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
                    "WinAutoFix AI Enterprise — Đang bảo vệ Windows",
                )
                self.tray.notify("WinAutoFix AI — Hoàn tất Quét sâu", report.summary)

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title="Kết quả Quét sâu & Sửa lỗi nhanh (1-Click Auto-Fix)",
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

    def trigger_ai_capture_fix(
        self,
        initial_prompt: str = "",
        skip_dialog: bool = False,
        include_screenshot: bool = True,
        include_deep_scan: bool = True,
        attached_file: str | None = None,
    ) -> None:
        """Open Pre-Scan Prompt Dialog (or run directly) -> Multi-Model AI Diagnosis -> Safe Auto-Fix."""
        if skip_dialog:
            self._execute_ai_diagnosis(
                user_prompt=initial_prompt,
                include_screenshot=include_screenshot,
                include_deep_scan=include_deep_scan,
                attached_file=attached_file,
            )
            return

        def _show_prompt_dialog() -> None:
            AIScanRequestDialog(
                self.root,
                initial_prompt=initial_prompt,
                on_submit=lambda p, inc_s, inc_d, fpath: self._execute_ai_diagnosis(
                    user_prompt=p,
                    include_screenshot=inc_s,
                    include_deep_scan=inc_d,
                    attached_file=fpath,
                ),
            )

        self.post_ui(_show_prompt_dialog)

    def _execute_ai_diagnosis(
        self,
        user_prompt: str,
        include_screenshot: bool,
        include_deep_scan: bool,
        attached_file: str | None,
    ) -> None:
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ AI/sửa lỗi khác đang chạy.")
            return

        self.tray.set_status("working", "WinAutoFix AI — AI đang phân tích & chẩn đoán lỗi...")

        # Hide Dashboard briefly ONLY if user chose to capture the screen
        if include_screenshot:
            def _hide_own_dashboard() -> None:
                if self._dashboard is not None and self._dashboard.winfo_exists():
                    if str(self._dashboard.state()) != "withdrawn":
                        self._dashboard.withdraw()

            self.post_ui(_hide_own_dashboard)

        def _worker() -> None:
            progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
            try:
                if include_screenshot:
                    time.sleep(0.35)

                dlg_ready = threading.Event()

                def _spawn_progress(initial_msg: str) -> None:
                    def _spawn() -> None:
                        progress_holder["dlg"] = ProgressDialog(
                            self.root,
                            "🤖 AI Chẩn đoán & Sửa lỗi Doanh nghiệp",
                            initial_msg,
                        )
                        dlg_ready.set()

                    self.post_ui(_spawn)
                    dlg_ready.wait(timeout=2.0)

                def _on_progress(pct: int, msg: str) -> None:
                    threshold = 18 if include_screenshot else 1
                    if pct >= threshold and progress_holder["dlg"] is None:
                        _spawn_progress(msg)
                    if progress_holder["dlg"]:
                        progress_holder["dlg"].update_progress(pct, msg)

                if not include_screenshot:
                    _spawn_progress("Đang khởi chạy AI phân tích theo yêu cầu của bạn...")

                result = self._ai_engine.analyze_screen_and_fix(
                    confirm_callback=self._request_two_step_confirmation,
                    progress_cb=_on_progress,
                    user_prompt=user_prompt,
                    include_screenshot=include_screenshot,
                    include_deep_scan=include_deep_scan,
                    attached_file=attached_file,
                )

                if progress_holder["dlg"]:
                    progress_holder["dlg"].close_safe()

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

                self.tray.set_status("ok", "WinAutoFix AI Enterprise — Đang bảo vệ Windows")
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

                self.tray.set_status(
                    "ok" if report.success else "error",
                    "WinAutoFix AI Enterprise — Đang bảo vệ Windows",
                )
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
        """1-Click System, Proxy, Network & Enterprise Services Repair."""
        if not self._busy_lock.acquire(blocking=False):
            self.tray.notify("WinAutoFix AI", "Đang có tác vụ sửa lỗi đang chạy.")
            return

        self.tray.set_status("working", "WinAutoFix AI — Đang sửa lỗi Hệ thống, Mạng & Proxy...")
        progress_holder: dict[str, ProgressDialog | None] = {"dlg": None}
        ready = threading.Event()

        def _open() -> None:
            progress_holder["dlg"] = ProgressDialog(
                self.root,
                "🛠️ Sửa lỗi Hệ thống, Mạng & Proxy",
                "Đang kiểm tra Proxy, làm mới DNS/Winsock và tối ưu hệ thống...",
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
                    dlg.update_progress(15, "Đang kiểm tra & gỡ bỏ Proxy hệ thống bị kẹt (nếu có)...")
                proxy_res = self._enterprise_repair.fix_dead_proxy()
                actions.append(proxy_res.summary)

                if dlg:
                    dlg.update_progress(40, "Đang Reset Mạng & làm mới DNS (FlushDNS, Winsock, IP)...")
                net_res = self._system_repair.reset_network_and_dns()
                actions.append(net_res.summary)
                actions.extend(net_res.details)

                if dlg:
                    dlg.update_progress(70, "Đang đồng bộ giờ, khôi phục Windows Installer & chia sẻ LAN/SMB...")
                ent_res = self._enterprise_repair.repair_enterprise_services()
                actions.append(ent_res.summary)

                if dlg:
                    dlg.update_progress(88, "Đang dọn dẹp tệp tin tạm (%TEMP%, Windows\\Temp, Prefetch)...")
                temp_res = self._system_repair.clean_temp_files()
                actions.append(temp_res.summary)

                if dlg:
                    dlg.update_progress(100, "Hoàn tất Sửa lỗi Hệ thống & Mạng!")
                    dlg.close_safe()

                self.tray.set_status("ok", "WinAutoFix AI Enterprise — Đang bảo vệ Windows")
                self.tray.notify("WinAutoFix AI", "Đã hoàn tất gỡ Proxy chết, Reset Mạng, dịch vụ LAN và dọn rác.")

                self.post_ui(
                    lambda: DiagnosisPopup(
                        self.root,
                        title="Hoàn tất Sửa lỗi Hệ thống, Mạng & Proxy",
                        category="network",
                        root_cause=(
                            "Đã hoàn thành kiểm tra Proxy hệ thống, làm mới DNS/Winsock/TCP-IP, "
                            "khôi phục dịch vụ doanh nghiệp và dọn dẹp tệp tạm."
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

    def run(self) -> None:
        self.logger.info(
            "Khởi chạy WinAutoFix AI Enterprise v%s (Admin=%s, Minimized=%s).",
            self.config.get("version", "2.0.0"),
            is_admin(),
            self._start_minimized,
        )
        self.tray.start()
        self.monitor.start()

        if not self._start_minimized:
            self.trigger_open_dashboard()
        else:
            self.tray.notify(
                "WinAutoFix AI Enterprise đang chạy ngầm",
                "Chuột phải biểu tượng ở khay hệ thống để Quét sâu, Sửa Office hoặc AI Chẩn đoán.",
            )

        self.root.after(120, self._drain_ui_queue)
        self.root.mainloop()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WinAutoFix AI Enterprise — Tự động chẩn đoán & sửa lỗi Windows")
    parser.add_argument("--minimized", action="store_true", help="Khởi chạy ẩn xuống khay hệ thống.")
    parser.add_argument("--dashboard", action="store_true", help="Mở sẵn Bảng điều khiển (Dashboard).")
    parser.add_argument("--no-uac", action="store_true", help="Không tự yêu cầu nâng quyền UAC lúc khởi động.")
    return parser.parse_args(argv)


def main() -> int:
    enable_dpi_awareness()
    args = parse_args()

    if sys.platform == "win32" and not args.no_uac and not is_admin():
        if elevate_as_admin():
            return 0

    lock = SingleInstanceLock()
    if not lock.acquire():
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
