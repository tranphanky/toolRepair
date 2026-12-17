"""Modern minimalist CustomTkinter Dashboard for WinAutoFix AI."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import Any, Callable

import customtkinter as ctk
import psutil

from core.ai_engine import AIEngine
from core.config_manager import ConfigManager
from core.logger import (
    clear_log_file,
    get_log_file_path,
    get_logger,
    get_resource_dir,
    read_log_entries,
)
from core.model_manager import (
    MODE_AUTO_BALANCED,
    MODE_AUTO_HIGH_QUOTA,
    MODE_MANUAL,
    ModelManager,
)
from core.printer_fix import PrinterDoctor
from core.system_fix import SystemRepair
from core.system_utils import elevate_as_admin, is_admin
from ui.theme import COLORS, FONT_FAMILY, MONO_FONT

logger = get_logger("Dashboard")

MODEL_MODE_LABELS = {
    MODE_AUTO_BALANCED: "Tự động thông minh (Flash -> Flash Lite -> Gemma)",
    MODE_AUTO_HIGH_QUOTA: "Tự động tiết kiệm hạn mức (Ưu tiên 500–14.4K RPD)",
    MODE_MANUAL: "Chọn model thủ công",
}


class DashboardWindow(ctk.CTkToplevel):
    """Main control panel (Overview, Repair Tools, Logs, Settings).

    Closing the window hides it back to the System Tray so WinAutoFix AI continues
    running silently in the background with minimal RAM.
    """

    def __init__(
        self,
        master: Any,
        config: ConfigManager,
        on_quick_autofix: Callable[[], None],
        on_ai_capture_fix: Callable[[], None],
        on_printer_doctor: Callable[[], None],
        on_system_network_fix: Callable[[], None],
        on_quit_app: Callable[[], None],
        model_manager: ModelManager | None = None,
    ) -> None:
        super().__init__(master)
        self.config = config
        self.on_quick_autofix = on_quick_autofix
        self.on_ai_capture_fix = on_ai_capture_fix
        self.on_printer_doctor = on_printer_doctor
        self.on_system_network_fix = on_system_network_fix
        self.on_quit_app = on_quit_app

        self._sys_repair = SystemRepair()
        self._printer_doctor = PrinterDoctor()
        self._model_manager = model_manager or ModelManager(config)
        self._ai_engine = AIEngine(config, model_manager=self._model_manager)
        self._metrics_job: str | None = None
        self._tool_busy = False
        self._model_label_to_key: dict[str, str] = {}

        self.title("WinAutoFix AI — Bảng điều khiển")
        self.configure(fg_color=COLORS["bg_app"])
        self.minsize(920, 620)
        self._center_window(980, 660)
        self._apply_icon()

        # Minimize to System Tray instead of killing the background app
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._pages: dict[str, ctk.CTkFrame] = {}

        self._build_layout()
        self._select_tab("overview")
        self._schedule_metrics_refresh()

    def _apply_icon(self) -> None:
        ico = get_resource_dir() / "assets" / "app.ico"
        if ico.exists():
            try:
                self.after(150, lambda: self.iconbitmap(str(ico)))
            except Exception:
                pass

    def _center_window(self, width: int, height: int) -> None:
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(0, (sw - width) // 2)
        y = max(0, (sh - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def show_window(self, tab: str | None = None) -> None:
        """Bring Dashboard to front and resume lightweight live metrics."""
        self.deiconify()
        self.lift()
        self.focus_force()
        if tab and tab in self._pages:
            self._select_tab(tab)
        self._refresh_logs_view()
        self._schedule_metrics_refresh()

    def hide_to_tray(self) -> None:
        """Hide Dashboard cleanly and stop UI polling timers to save CPU/RAM."""
        if self._metrics_job is not None:
            try:
                self.after_cancel(self._metrics_job)
            except Exception:
                pass
            self._metrics_job = None
        self.withdraw()

    # ------------------------------------------------------------------
    # Main Layout (Sidebar + Multi-page Content Area)
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Left Sidebar
        sidebar = ctk.CTkFrame(
            self,
            width=225,
            corner_radius=0,
            fg_color=COLORS["bg_sidebar"],
            border_width=1,
            border_color=COLORS["border"],
        )
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        brand_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand_frame.pack(fill="x", padx=18, pady=(22, 18))

        ctk.CTkLabel(
            brand_frame,
            text="⚡ WinAutoFix AI",
            font=(FONT_FAMILY, 19, "bold"),
            text_color=COLORS["accent"],
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            brand_frame,
            text=f"v{self.config.get('version', '1.0.0')} • Trợ lý sửa lỗi Windows",
            font=(FONT_FAMILY, 11),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        nav_items = [
            ("overview", "🏠  Tổng quan & Sửa nhanh"),
            ("tools", "🛠️  Công cụ Sửa lỗi"),
            ("logs", "📜  Lịch sử & Nhật ký"),
            ("settings", "⚙️  Cài đặt & AI Key"),
        ]
        for key, label in nav_items:
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                anchor="w",
                height=42,
                corner_radius=10,
                font=(FONT_FAMILY, 13, "bold"),
                fg_color="transparent",
                hover_color=COLORS["bg_card_alt"],
                text_color=COLORS["text_primary"],
                command=lambda k=key: self._select_tab(k),
            )
            btn.pack(fill="x", padx=12, pady=4)
            self._nav_buttons[key] = btn

        # Bottom Admin & Tray info
        bottom_box = ctk.CTkFrame(sidebar, fg_color=COLORS["bg_card_alt"], corner_radius=10)
        bottom_box.pack(side="bottom", fill="x", padx=12, pady=14)

        admin_ok = is_admin()
        admin_txt = "🛡️ Quyền Administrator: BẬT" if admin_ok else "⚠️ Chưa có quyền Admin"
        admin_col = COLORS["success"] if admin_ok else COLORS["warning"]
        ctk.CTkLabel(
            bottom_box,
            text=admin_txt,
            font=(FONT_FAMILY, 11, "bold"),
            text_color=admin_col,
        ).pack(padx=10, pady=(10, 4))

        if not admin_ok and sys.platform == "win32":
            ctk.CTkButton(
                bottom_box,
                text="Nâng quyền Admin (UAC)",
                height=30,
                font=(FONT_FAMILY, 11, "bold"),
                fg_color=COLORS["warning"],
                hover_color="#B45309",
                command=self._handle_elevate_admin,
            ).pack(fill="x", padx=10, pady=(2, 6))

        ctk.CTkButton(
            bottom_box,
            text="Thu nhỏ xuống khay hệ thống",
            height=30,
            font=(FONT_FAMILY, 11),
            fg_color=("gray82", "#334155"),
            hover_color=("gray72", "#475569"),
            text_color=COLORS["text_primary"],
            command=self.hide_to_tray,
        ).pack(fill="x", padx=10, pady=(2, 10))

        # Main Content Stack
        content = ctk.CTkFrame(self, fg_color="transparent")
        content.grid(row=0, column=1, sticky="nsew", padx=20, pady=18)
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=1)

        self._pages["overview"] = self._build_overview_page(content)
        self._pages["tools"] = self._build_tools_page(content)
        self._pages["logs"] = self._build_logs_page(content)
        self._pages["settings"] = self._build_settings_page(content)

        self._active_tab: str | None = None

    def _select_tab(self, key: str) -> None:
        if key not in self._pages:
            return
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color=COLORS["accent"], text_color="#FFFFFF")
            else:
                btn.configure(fg_color="transparent", text_color=COLORS["text_primary"])

        for k, page in self._pages.items():
            if k == key:
                page.grid(row=0, column=0, sticky="nsew")
            else:
                page.grid_remove()

        self._active_tab = key
        if key == "logs":
            self._refresh_logs_view()
        elif key == "settings":
            self._refresh_model_quota_view()

    # ------------------------------------------------------------------
    # Tab 1: Overview & 1-Click Actions
    # ------------------------------------------------------------------

    def _build_overview_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Tổng quan hệ thống",
            font=(FONT_FAMILY, 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            page,
            text="Theo dõi tình trạng Windows theo thời gian thực và tự động sửa lỗi chỉ với 1 cú click.",
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 16))

        # Live metric cards row
        metrics_row = ctk.CTkFrame(page, fg_color="transparent")
        metrics_row.pack(fill="x", pady=(0, 18))
        for i in range(4):
            metrics_row.grid_columnconfigure(i, weight=1)

        self._cpu_val = self._create_metric_card(metrics_row, 0, "CPU", "--%", "Tải bộ xử lý")
        self._ram_val = self._create_metric_card(metrics_row, 1, "RAM", "--%", "Bộ nhớ đang dùng")
        self._spooler_val = self._create_metric_card(metrics_row, 2, "Print Spooler", "Đang kiểm tra", "Dịch vụ máy in")
        self._net_val = self._create_metric_card(metrics_row, 3, "Mạng & DNS", "Đang kiểm tra", "Kết nối Internet")

        # 1-Click Action Cards Grid (2x2)
        ctk.CTkLabel(
            page,
            text="Tác vụ tự động 1-Click",
            font=(FONT_FAMILY, 16, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(4, 10))

        grid = ctk.CTkFrame(page, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_rowconfigure(0, weight=1)
        grid.grid_rowconfigure(1, weight=1)

        self._create_action_card(
            grid,
            0,
            0,
            "⚡ Quét & Sửa lỗi nhanh (1-Click)",
            "Tự kiểm tra Print Spooler, Mạng/DNS, Event Viewer 15 phút, dọn file tạm và phát hiện tiến trình treo.",
            "Chạy Auto-Fix ngay",
            COLORS["accent"],
            COLORS["accent_hover"],
            self.on_quick_autofix,
        )
        self._create_action_card(
            grid,
            0,
            1,
            "🤖 AI Chụp & Sửa lỗi màn hình",
            "Chụp ảnh cửa sổ lỗi đang mở, gửi Gemini 2.5 Flash phân tích và tự động thực thi phương án an toàn.",
            "Chụp & Phân tích AI",
            COLORS["purple"],
            COLORS["purple_hover"],
            self.on_ai_capture_fix,
        )
        self._create_action_card(
            grid,
            1,
            0,
            "🖨️ Sửa lỗi Máy in (Printer Doctor)",
            "Xóa sạch lệnh in bị kẹt, khởi động lại Spooler, đưa cổng USB/WSD/TCP-IP về Online & nhận diện lỗi phần cứng.",
            "Chạy Printer Doctor",
            COLORS["warning"],
            "#B45309",
            self.on_printer_doctor,
        )
        self._create_action_card(
            grid,
            1,
            1,
            "🛠️ Sửa Windows & Reset Mạng",
            "Làm mới DNS, Reset Winsock/TCP-IP, dọn sạch %TEMP% & Windows\\Temp và xử lý Explorer bị đơ.",
            "Sửa Hệ thống & Mạng",
            COLORS["success"],
            "#15803D",
            self.on_system_network_fix,
        )
        return page

    def _create_metric_card(
        self, parent: Any, col: int, title: str, initial: str, subtitle: str
    ) -> ctk.CTkLabel:
        card = ctk.CTkFrame(
            parent,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
        )
        card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 6, 0 if col == 3 else 6))

        ctk.CTkLabel(
            card, text=title, font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["text_secondary"], anchor="w"
        ).pack(fill="x", padx=14, pady=(12, 2))
        val_lbl = ctk.CTkLabel(
            card, text=initial, font=(FONT_FAMILY, 20, "bold"), text_color=COLORS["text_primary"], anchor="w"
        )
        val_lbl.pack(fill="x", padx=14, pady=(0, 2))
        ctk.CTkLabel(
            card, text=subtitle, font=(FONT_FAMILY, 11), text_color=COLORS["text_secondary"], anchor="w"
        ).pack(fill="x", padx=14, pady=(0, 12))
        return val_lbl

    def _create_action_card(
        self,
        parent: Any,
        row: int,
        col: int,
        title: str,
        desc: str,
        btn_text: str,
        btn_color: Any,
        btn_hover: Any,
        command: Callable[[], None],
    ) -> None:
        card = ctk.CTkFrame(
            parent,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=14,
        )
        card.grid(
            row=row,
            column=col,
            sticky="nsew",
            padx=(0 if col == 0 else 8, 0 if col == 1 else 8),
            pady=(0 if row == 0 else 8, 0 if row == 1 else 8),
        )

        ctk.CTkLabel(
            card,
            text=title,
            font=(FONT_FAMILY, 15, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=18, pady=(16, 6))

        ctk.CTkLabel(
            card,
            text=desc,
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            justify="left",
            wraplength=290,
        ).pack(fill="x", padx=18, pady=(0, 14))

        ctk.CTkButton(
            card,
            text=btn_text,
            command=command,
            fg_color=btn_color,
            hover_color=btn_hover,
            text_color="#FFFFFF",
            font=(FONT_FAMILY, 13, "bold"),
            height=38,
            corner_radius=9,
        ).pack(side="bottom", fill="x", padx=18, pady=(0, 16))

    # ------------------------------------------------------------------
    # Tab 2: Detailed System & Printer Repair Tools
    # ------------------------------------------------------------------

    def _build_tools_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Công cụ Sửa lỗi Chuyên sâu",
            font=(FONT_FAMILY, 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            page,
            text="Thực thi từng tác vụ sửa lỗi Windows, Mạng và Máy in chạy ẩn hoàn toàn (không nháy cửa sổ CMD).",
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        btn_grid = ctk.CTkFrame(page, fg_color="transparent")
        btn_grid.pack(fill="x", pady=(0, 14))
        for c in range(2):
            btn_grid.grid_columnconfigure(c, weight=1)

        tools = [
            ("🖨️ Printer Doctor (Dọn lệnh in & Spooler)", self._tool_printer_doctor),
            ("🌐 Reset Mạng & DNS (FlushDNS + Winsock + IP)", self._tool_reset_network),
            ("🧹 Dọn file tạm (%TEMP%, Windows\\Temp, Prefetch)", self._tool_clean_temp),
            ("🔄 Khởi động lại Taskbar (explorer.exe)", self._tool_restart_explorer),
            ("🔧 Sửa file hệ thống Windows (sfc /scannow)", self._tool_run_sfc),
            ("💿 Khôi phục ảnh Windows (DISM RestoreHealth)", self._tool_run_dism),
            ("📋 Đọc lỗi Event Viewer (15 phút gần nhất)", self._tool_check_events),
            ("📈 Kiểm tra tiến trình chiếm >90% CPU/RAM", self._tool_check_processes),
        ]

        for idx, (label, fn) in enumerate(tools):
            r, c = divmod(idx, 2)
            ctk.CTkButton(
                btn_grid,
                text=label,
                command=fn,
                anchor="w",
                height=42,
                corner_radius=10,
                font=(FONT_FAMILY, 13, "bold"),
                fg_color=COLORS["bg_card"],
                hover_color=COLORS["bg_card_alt"],
                border_width=1,
                border_color=COLORS["border"],
                text_color=COLORS["text_primary"],
            ).grid(row=r, column=c, sticky="ew", padx=(0 if c == 0 else 6, 0 if c == 1 else 6), pady=5)

        # Progress bar + Output console
        out_card = ctk.CTkFrame(
            page,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
        )
        out_card.pack(fill="both", expand=True)

        top_bar = ctk.CTkFrame(out_card, fg_color="transparent")
        top_bar.pack(fill="x", padx=14, pady=(12, 6))

        self._tool_status_lbl = ctk.CTkLabel(
            top_bar,
            text="Sẵn sàng thực thi công cụ.",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        self._tool_status_lbl.pack(side="left", fill="x", expand=True)

        self._tool_pct_lbl = ctk.CTkLabel(
            top_bar,
            text="0%",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["accent"],
        )
        self._tool_pct_lbl.pack(side="right")

        self._tool_progress = ctk.CTkProgressBar(out_card, height=10, progress_color=COLORS["accent"])
        self._tool_progress.pack(fill="x", padx=14, pady=(0, 10))
        self._tool_progress.set(0.0)

        self._tool_console = ctk.CTkTextbox(
            out_card,
            font=(MONO_FONT, 12),
            fg_color=COLORS["bg_card_alt"],
            corner_radius=8,
        )
        self._tool_console.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self._tool_console.insert("1.0", "Chọn một công cụ phía trên để bắt đầu kiểm tra và sửa lỗi...\n")
        self._tool_console.configure(state="disabled")

        return page

    def _set_tool_output(self, text: str, append: bool = False) -> None:
        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._tool_console.configure(state="normal")
            if not append:
                self._tool_console.delete("1.0", "end")
            self._tool_console.insert("end", text + "\n")
            self._tool_console.see("end")
            self._tool_console.configure(state="disabled")

        self.after(0, _apply)

    def _set_tool_progress(self, pct: int, msg: str) -> None:
        clamped = max(0, min(100, int(pct)))

        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._tool_progress.set(clamped / 100.0)
            self._tool_pct_lbl.configure(text=f"{clamped}%")
            self._tool_status_lbl.configure(text=msg)

        self.after(0, _apply)

    def _run_tool_async(self, title: str, worker: Callable[[], str]) -> None:
        if self._tool_busy:
            self._set_tool_output("⚠️ Đang có tác vụ khác chạy, vui lòng đợi hoàn tất...", append=True)
            return
        self._tool_busy = True
        self._set_tool_progress(5, f"Đang chạy: {title}...")
        self._set_tool_output(f"▶ Bắt đầu: {title}\n" + "-" * 60, append=False)

        def _target() -> None:
            try:
                report_text = worker()
                self._set_tool_output(report_text, append=True)
                self._set_tool_progress(100, f"Hoàn tất: {title}")
            except Exception as exc:
                self._set_tool_output(f"❌ Lỗi khi thực thi: {exc}", append=True)
                self._set_tool_progress(0, f"Lỗi: {title}")
            finally:
                self._tool_busy = False

        threading.Thread(target=_target, daemon=True).start()

    def _tool_printer_doctor(self) -> None:
        def _work() -> str:
            rep = self._printer_doctor.auto_fix_printers(progress_cb=self._set_tool_progress)
            lines = [f"Kết luận: {rep.summary}", f"Trạng thái Print Spooler: {rep.spooler_status}", ""]
            if rep.actions_taken:
                lines.append("Các bước đã thực hiện:")
                lines.extend(f"  • {a}" for a in rep.actions_taken)
            if rep.hardware_errors:
                lines.append("\n⚠️ LỖI PHẦN CỨNG PHÁT HIỆN:")
                for hw in rep.hardware_errors:
                    lines.append(f"  [{hw.code}] {hw.title}")
                    lines.append(f"  Nguyên nhân: {hw.root_cause}")
                    lines.extend(f"    {s}" for s in hw.manual_steps)
            return "\n".join(lines)

        self._run_tool_async("Printer Doctor", _work)

    def _tool_reset_network(self) -> None:
        def _work() -> str:
            res = self._sys_repair.reset_network_and_dns(progress_cb=self._set_tool_progress)
            return "\n".join([res.summary, "", *res.details])

        self._run_tool_async("Reset Mạng & DNS", _work)

    def _tool_clean_temp(self) -> None:
        def _work() -> str:
            res = self._sys_repair.clean_temp_files(progress_cb=self._set_tool_progress)
            return "\n".join([res.summary, "", *res.details])

        self._run_tool_async("Dọn tệp tin tạm", _work)

    def _tool_restart_explorer(self) -> None:
        def _work() -> str:
            res = self._sys_repair.restart_explorer(progress_cb=self._set_tool_progress)
            return res.summary

        self._run_tool_async("Khởi động lại Explorer", _work)

    def _tool_run_sfc(self) -> None:
        def _work() -> str:
            res = self._sys_repair.repair_system_files_sfc(progress_cb=self._set_tool_progress)
            return "\n".join([res.summary, "", *res.details])

        self._run_tool_async("SFC /scannow", _work)

    def _tool_run_dism(self) -> None:
        def _work() -> str:
            res = self._sys_repair.repair_system_image_dism(progress_cb=self._set_tool_progress)
            return "\n".join([res.summary, "", *res.details])

        self._run_tool_async("DISM RestoreHealth", _work)

    def _tool_check_events(self) -> None:
        def _work() -> str:
            self._set_tool_progress(40, "Đang đọc nhật ký Event Viewer (System & Application)...")
            events = self._sys_repair.get_recent_event_errors(minutes=15, max_events=25)
            lines = [self._sys_repair.summarize_event_errors(events), ""]
            for ev in events:
                lines.append(f"[{ev.time_created}] [{ev.log_name}/{ev.level}] {ev.provider} (ID {ev.event_id})")
                if ev.message:
                    lines.append(f"   ↳ {ev.message}")
            return "\n".join(lines)

        self._run_tool_async("Quét Event Viewer (15 phút)", _work)

    def _tool_check_processes(self) -> None:
        def _work() -> str:
            self._set_tool_progress(45, "Đang đo CPU, RAM và kiểm tra tiến trình bị treo...")
            alert = self._sys_repair.check_high_resource_processes()
            lines = [
                f"CPU tổng: {alert.cpu_percent}% | RAM tổng: {alert.ram_percent}% "
                f"({alert.ram_used_gb}/{alert.ram_total_gb} GB)",
                f"Đánh giá: {'⚠️ Phát hiện tải cao hoặc ứng dụng treo!' if alert.is_abnormal else '✅ Hệ thống ổn định.'}",
                "",
            ]
            if alert.heavy_processes:
                lines.append("Các tiến trình tiêu thụ tài nguyên cao:")
                for p in alert.heavy_processes:
                    lines.append(f"  • {p['name']} (PID {p['pid']}): CPU {p['cpu_percent']}% | RAM {p['ram_percent']}%")
            if alert.hung_processes:
                lines.append("\nỨng dụng đang bị treo (Not Responding):")
                for h in alert.hung_processes:
                    lines.append(f"  • {h['name']} (PID {h['pid']}) — {h['title']}")
            return "\n".join(lines)

        self._run_tool_async("Kiểm tra tài nguyên CPU/RAM", _work)

    # ------------------------------------------------------------------
    # Tab 3: Logs Viewer (logs/autofix.log)
    # ------------------------------------------------------------------

    def _build_logs_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            header,
            text="Lịch sử & Nhật ký sửa lỗi (logs/autofix.log)",
            font=(FONT_FAMILY, 20, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(side="left")

        toolbar = ctk.CTkFrame(page, fg_color="transparent")
        toolbar.pack(fill="x", pady=(0, 10))

        self._log_search_var = ctk.StringVar()
        search_entry = ctk.CTkEntry(
            toolbar,
            textvariable=self._log_search_var,
            placeholder_text="Lọc nhật ký theo từ khóa (ví dụ: Spooler, AI, SAFETY)...",
            height=36,
            font=(FONT_FAMILY, 13),
        )
        search_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        search_entry.bind("<KeyRelease>", lambda _e: self._refresh_logs_view())

        ctk.CTkButton(
            toolbar, text="Làm mới", width=95, height=36, command=self._refresh_logs_view,
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], font=(FONT_FAMILY, 12, "bold"),
        ).pack(side="left", padx=4)

        ctk.CTkButton(
            toolbar, text="Mở thư mục Log", width=130, height=36, command=self._open_log_folder,
            fg_color=("gray78", "#334155"), hover_color=("gray68", "#475569"),
            text_color=COLORS["text_primary"], font=(FONT_FAMILY, 12),
        ).pack(side="left", padx=4)

        ctk.CTkButton(
            toolbar, text="Xóa Log", width=85, height=36, command=self._handle_clear_logs,
            fg_color=COLORS["danger"], hover_color="#B91C1C", font=(FONT_FAMILY, 12, "bold"),
        ).pack(side="left", padx=(4, 0))

        self._log_textbox = ctk.CTkTextbox(
            page,
            font=(MONO_FONT, 12),
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
        )
        self._log_textbox.pack(fill="both", expand=True)
        return page

    def _refresh_logs_view(self) -> None:
        if not hasattr(self, "_log_textbox") or not self.winfo_exists():
            return
        keyword = self._log_search_var.get().strip().lower()
        entries = read_log_entries(max_lines=400)
        if keyword:
            entries = [line for line in entries if keyword in line.lower()]
        content = "\n".join(entries) if entries else "Chưa có nhật ký hoạt động nào."

        self._log_textbox.configure(state="normal")
        self._log_textbox.delete("1.0", "end")
        self._log_textbox.insert("1.0", content)
        self._log_textbox.see("end")
        self._log_textbox.configure(state="disabled")

    def _open_log_folder(self) -> None:
        folder = get_log_file_path().parent
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            logger.warning("Không mở được thư mục log: %s", exc)

    def _handle_clear_logs(self) -> None:
        clear_log_file()
        self._refresh_logs_view()

    # ------------------------------------------------------------------
    # Tab 4: Settings (Gemini API Key, Auto-start, Monitoring, Theme)
    # ------------------------------------------------------------------

    def _build_settings_page(self, parent: Any) -> ctk.CTkFrame:
        wrapper = ctk.CTkFrame(parent, fg_color="transparent")
        page = ctk.CTkScrollableFrame(wrapper, fg_color="transparent")
        page.pack(fill="both", expand=True)

        ctk.CTkLabel(
            page,
            text="Cài đặt WinAutoFix AI",
            font=(FONT_FAMILY, 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        # --- Card 1: Gemini AI & Multi-Model Auto-Failover Configuration ---
        ai_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        ai_card.pack(fill="x", pady=(0, 14))

        ctk.CTkLabel(
            ai_card,
            text="🤖 Cấu hình AI & Chọn Model linh hoạt (Tự động chuyển khi hết hạn mức)",
            font=(FONT_FAMILY, 15, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 4))

        ctk.CTkLabel(
            ai_card,
            text="API Key được mã hóa cục bộ bằng Windows DPAPI. Hỗ trợ đầy đủ Gemini 3.8/3.6/3.5/3.1/2.5, Hydrogen & Gemma 4.",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", padx=18, pady=(0, 10))

        key_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        key_row.pack(fill="x", padx=18, pady=(0, 8))

        existing_key = self.config.get_api_key()
        self._api_key_entry = ctk.CTkEntry(
            key_row,
            placeholder_text="Dán Gemini API Key (bắt đầu bằng AIza...) tại đây",
            show="•",
            height=38,
            font=(MONO_FONT, 13),
        )
        if existing_key:
            self._api_key_entry.insert(0, existing_key)
        self._api_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self._key_visible = False
        self._toggle_key_btn = ctk.CTkButton(
            key_row,
            text="Hiện",
            width=64,
            height=38,
            fg_color=("gray80", "#334155"),
            hover_color=("gray70", "#475569"),
            text_color=COLORS["text_primary"],
            command=self._toggle_api_key_visibility,
        )
        self._toggle_key_btn.pack(side="left")

        btn_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=18, pady=(4, 6))

        ctk.CTkButton(
            btn_row,
            text="💾 Lưu API Key",
            height=36,
            width=135,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=self._save_api_key,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row,
            text="🔌 Kiểm tra kết nối AI",
            height=36,
            width=165,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["purple"],
            hover_color=COLORS["purple_hover"],
            command=self._test_api_key_async,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row,
            text="🔄 Đồng bộ Model từ API",
            height=36,
            width=185,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["success"],
            hover_color="#15803D",
            command=self._sync_models_async,
        ).pack(side="left")

        self._api_status_lbl = ctk.CTkLabel(
            ai_card,
            text="Lấy API Key miễn phí tại: https://aistudio.google.com/apikey",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=650,
            justify="left",
        )
        self._api_status_lbl.pack(fill="x", padx=18, pady=(4, 12))

        # Model Selection Mode
        mode_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        mode_row.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            mode_row, text="Chế độ chọn Model:", font=(FONT_FAMILY, 13, "bold"), text_color=COLORS["text_primary"]
        ).pack(side="left")

        cur_mode = self.config.get("model_selection_mode", MODE_AUTO_BALANCED)
        self._model_mode_menu = ctk.CTkOptionMenu(
            mode_row,
            values=list(MODEL_MODE_LABELS.values()),
            command=self._on_model_mode_change,
            width=360,
        )
        self._model_mode_menu.set(MODEL_MODE_LABELS.get(cur_mode, MODEL_MODE_LABELS[MODE_AUTO_BALANCED]))
        self._model_mode_menu.pack(side="right")

        # Preferred Model Selector
        model_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        model_row.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            model_row, text="Model ưu tiên (khi chọn thủ công):", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")

        self._model_menu = ctk.CTkOptionMenu(
            model_row,
            values=["Đang tải..."],
            command=self._on_preferred_model_change,
            width=360,
        )
        self._model_menu.pack(side="right")
        self._reload_model_dropdown()

        # Auto-Failover Switch
        self._auto_fallback_var = ctk.BooleanVar(value=bool(self.config.get("auto_model_fallback", True)))
        ctk.CTkSwitch(
            ai_card,
            text="Tự động kiểm tra hạn mức & chuyển sang model khác khi chạm RPM/RPD (429) hoặc quá tải (503)",
            variable=self._auto_fallback_var,
            command=self._on_toggle_auto_fallback,
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=(2, 10))

        # Capture Mode selector
        cap_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        cap_row.pack(fill="x", padx=18, pady=(0, 12))
        ctk.CTkLabel(
            cap_row, text="Chế độ chụp ảnh AI:", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")

        cap_labels = {"active_window": "Cửa sổ lỗi đang mở (Khuyên dùng)", "full_screen": "Toàn màn hình"}
        current_cap = cap_labels.get(self.config.get("capture_mode", "active_window"), cap_labels["active_window"])
        self._cap_menu = ctk.CTkOptionMenu(
            cap_row,
            values=list(cap_labels.values()),
            command=self._on_capture_mode_change,
            width=360,
        )
        self._cap_menu.set(current_cap)
        self._cap_menu.pack(side="right")

        # Live Quota Monitor Box
        quota_header = ctk.CTkFrame(ai_card, fg_color="transparent")
        quota_header.pack(fill="x", padx=18, pady=(4, 6))
        ctk.CTkLabel(
            quota_header,
            text="📊 Trạng thái & Hạn mức các Model khả dụng (RPM / RPD):",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(side="left")

        ctk.CTkButton(
            quota_header,
            text="Xóa chờ (Cooldown)",
            width=135,
            height=28,
            font=(FONT_FAMILY, 11),
            fg_color=("gray80", "#334155"),
            hover_color=("gray70", "#475569"),
            text_color=COLORS["text_primary"],
            command=self._reset_model_cooldowns,
        ).pack(side="right", padx=(6, 0))

        ctk.CTkButton(
            quota_header,
            text="Làm mới",
            width=80,
            height=28,
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=self._refresh_model_quota_view,
        ).pack(side="right")

        self._quota_textbox = ctk.CTkTextbox(
            ai_card,
            height=185,
            font=(MONO_FONT, 11),
            fg_color=COLORS["bg_card_alt"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=8,
        )
        self._quota_textbox.pack(fill="x", padx=18, pady=(0, 16))
        self._refresh_model_quota_view()

        # --- Card 2: System & Monitoring ---
        sys_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        sys_card.pack(fill="x", pady=(0, 14))

        ctk.CTkLabel(
            sys_card,
            text="🖥️ Hệ thống & Giám sát ngầm",
            font=(FONT_FAMILY, 15, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        self._autostart_var = ctk.BooleanVar(value=self.config.is_auto_start_enabled())
        ctk.CTkSwitch(
            sys_card,
            text="Tự khởi động cùng Windows (Registry Run - chạy ẩn dưới khay hệ thống)",
            variable=self._autostart_var,
            command=self._on_toggle_autostart,
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        self._monitor_var = ctk.BooleanVar(value=bool(self.config.get("background_monitoring", True)))
        ctk.CTkSwitch(
            sys_card,
            text="Bật giám sát ngầm tự động (Print Spooler, lỗi phần cứng máy in, CPU/RAM >90%)",
            variable=self._monitor_var,
            command=self._on_toggle_monitor,
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        self._notify_var = ctk.BooleanVar(value=bool(self.config.get("notify_on_auto_fix", True)))
        ctk.CTkSwitch(
            sys_card,
            text="Hiển thị thông báo khay hệ thống khi tự động sửa lỗi",
            variable=self._notify_var,
            command=lambda: self.config.set("notify_on_auto_fix", self._notify_var.get()),
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        interval_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        interval_row.pack(fill="x", padx=18, pady=(8, 10))
        ctk.CTkLabel(
            interval_row, text="Chu kỳ quét giám sát ngầm:", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")
        interval_menu = ctk.CTkOptionMenu(
            interval_row,
            values=["30 giây", "60 giây", "120 giây", "300 giây"],
            command=self._on_interval_change,
            width=150,
        )
        interval_menu.set(f"{int(self.config.get('monitor_interval_seconds', 60))} giây")
        interval_menu.pack(side="right")

        theme_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        theme_row.pack(fill="x", padx=18, pady=(4, 16))
        ctk.CTkLabel(
            theme_row, text="Giao diện (Theme):", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")
        theme_map = {"dark": "Tối (Dark)", "light": "Sáng (Light)", "system": "Theo Windows"}
        theme_menu = ctk.CTkOptionMenu(
            theme_row,
            values=list(theme_map.values()),
            command=self._on_theme_change,
            width=150,
        )
        theme_menu.set(theme_map.get(self.config.get("theme", "dark"), "Tối (Dark)"))
        theme_menu.pack(side="right")

        self._settings_msg_lbl = ctk.CTkLabel(
            page, text="", font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["success"], anchor="w"
        )
        self._settings_msg_lbl.pack(fill="x", pady=(0, 8))

        return wrapper

    # ------------------------------------------------------------------
    # Settings Callbacks & Live Metrics Refresh
    # ------------------------------------------------------------------

    def _toggle_api_key_visibility(self) -> None:
        self._key_visible = not self._key_visible
        self._api_key_entry.configure(show="" if self._key_visible else "•")
        self._toggle_key_btn.configure(text="Ẩn" if self._key_visible else "Hiện")

    def _save_api_key(self) -> None:
        ok = self.config.set_api_key(self._api_key_entry.get())
        if ok:
            self._api_status_lbl.configure(
                text="✅ Đã lưu và mã hóa Gemini API Key an toàn trên máy!",
                text_color=COLORS["success"],
            )
        else:
            self._api_status_lbl.configure(
                text="❌ Không thể lưu config.json.",
                text_color=COLORS["danger"],
            )

    def _test_api_key_async(self) -> None:
        key = self._api_key_entry.get().strip()
        self._api_status_lbl.configure(
            text="⏳ Đang đồng bộ & kiểm tra kết nối tới các model AI...", text_color=COLORS["accent"]
        )

        def _worker() -> None:
            ok, msg = self._ai_engine.test_api_key(key)
            color = COLORS["success"] if ok else COLORS["danger"]
            prefix = "✅ " if ok else "❌ "

            def _apply() -> None:
                if not self.winfo_exists():
                    return
                self._api_status_lbl.configure(text=prefix + msg, text_color=color)
                self._reload_model_dropdown()
                self._refresh_model_quota_view()

            self.after(0, _apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _sync_models_async(self) -> None:
        key = self._api_key_entry.get().strip() or self.config.get_api_key()
        self._api_status_lbl.configure(
            text="⏳ Đang tải danh sách model khả dụng từ Google AI API...", text_color=COLORS["accent"]
        )

        def _worker() -> None:
            ok, msg, _ = self._model_manager.sync_models_from_api(key)
            color = COLORS["success"] if ok else COLORS["danger"]
            prefix = "✅ " if ok else "❌ "

            def _apply() -> None:
                if not self.winfo_exists():
                    return
                self._api_status_lbl.configure(text=prefix + msg, text_color=color)
                self._reload_model_dropdown()
                self._refresh_model_quota_view()

            self.after(0, _apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _reload_model_dropdown(self) -> None:
        models = self._model_manager.list_models()
        self._model_label_to_key = {}
        labels: list[str] = []
        selected_label: str | None = None
        current_key = str(self.config.get("gemini_model", "gemini-3.5-flash-lite")).lower()

        for m in models:
            badge = "✓ " if m.verified_in_api is True else ("" if m.verified_in_api is None else "○ ")
            label = f"{badge}{m.label_with_quota()}"
            self._model_label_to_key[label] = m.key
            labels.append(label)
            if m.key.lower() == current_key or m.api_id.lower() == current_key:
                selected_label = label

        if not labels:
            labels = ["Gemini 2.5 Flash"]
        self._model_menu.configure(values=labels)
        self._model_menu.set(selected_label or labels[0])

    def _on_model_mode_change(self, choice: str) -> None:
        reverse_map = {v: k for k, v in MODEL_MODE_LABELS.items()}
        mode = reverse_map.get(choice, MODE_AUTO_BALANCED)
        self.config.set("model_selection_mode", mode)
        self._settings_msg_lbl.configure(
            text=f"✅ Đã chuyển chế độ chọn Model: {choice}",
            text_color=COLORS["success"],
        )
        self._refresh_model_quota_view()

    def _on_preferred_model_change(self, choice: str) -> None:
        key = self._model_label_to_key.get(choice)
        if key:
            self.config.set("gemini_model", key)
            self._settings_msg_lbl.configure(
                text=f"✅ Đã đặt Model ưu tiên: {choice}",
                text_color=COLORS["success"],
            )
            self._refresh_model_quota_view()

    def _on_toggle_auto_fallback(self) -> None:
        enabled = self._auto_fallback_var.get()
        self.config.set("auto_model_fallback", enabled)
        self._settings_msg_lbl.configure(
            text=(
                "✅ Đã bật tự động chuyển sang model khác khi hết hạn mức."
                if enabled
                else "⚠️ Đã tắt tự động chuyển model dự phòng (chỉ dùng 1 model)."
            ),
            text_color=COLORS["success"] if enabled else COLORS["warning"],
        )

    def _reset_model_cooldowns(self) -> None:
        self._model_manager.reset_cooldowns()
        self._refresh_model_quota_view()
        self._settings_msg_lbl.configure(
            text="✅ Đã xóa toàn bộ trạng thái chờ (cooldown) của các model.",
            text_color=COLORS["success"],
        )

    def _refresh_model_quota_view(self) -> None:
        if not hasattr(self, "_quota_textbox") or not self.winfo_exists():
            return
        rows = self._model_manager.get_quota_status_rows()
        chain = [m.display_name for m in self._model_manager.get_candidate_chain(require_vision=True)[:4]]

        lines = [
            f"Thứ tự ưu tiên hiện tại: {' -> '.join(chain)}",
            "-" * 88,
            f"{'Model':<24} {'RPM':<8} {'RPD/ngày':<12} {'API':<6} {'Trạng thái'}",
            "-" * 88,
        ]
        for r in rows:
            rpd_lim = f"{r['rpd_limit']/1000:.1f}K" if r["rpd_limit"] >= 1000 else str(r["rpd_limit"])
            rpm_str = f"{r['rpm_used']}/{r['rpm_limit']}"
            rpd_str = f"{r['rpd_used']}/{rpd_lim}"
            api_mark = "OK" if r["verified"] is True else ("--" if r["verified"] is None else "N/A")
            icon = "✅" if r["available"] else "⏳"
            lines.append(
                f"{r['display_name'][:23]:<24} {rpm_str:<8} {rpd_str:<12} {api_mark:<6} {icon} {r['status']}"
            )

        self._quota_textbox.configure(state="normal")
        self._quota_textbox.delete("1.0", "end")
        self._quota_textbox.insert("1.0", "\n".join(lines))
        self._quota_textbox.configure(state="disabled")

    def _on_capture_mode_change(self, choice: str) -> None:
        mode = "active_window" if "Cửa sổ" in choice else "full_screen"
        self.config.set("capture_mode", mode)
        self._settings_msg_lbl.configure(text=f"Đã lưu chế độ chụp ảnh: {choice}")

    def _on_toggle_autostart(self) -> None:
        ok, msg = self.config.set_auto_start(self._autostart_var.get())
        self._settings_msg_lbl.configure(
            text=("✅ " if ok else "❌ ") + msg,
            text_color=COLORS["success"] if ok else COLORS["danger"],
        )

    def _on_toggle_monitor(self) -> None:
        enabled = self._monitor_var.get()
        self.config.set("background_monitoring", enabled)
        self._settings_msg_lbl.configure(
            text="✅ Đã bật giám sát ngầm." if enabled else "⏸️ Đã tạm tắt giám sát ngầm.",
            text_color=COLORS["success"],
        )

    def _on_interval_change(self, choice: str) -> None:
        try:
            seconds = int(choice.split()[0])
            self.config.set("monitor_interval_seconds", seconds)
            self._settings_msg_lbl.configure(text=f"✅ Đã đặt chu kỳ quét: {seconds} giây.")
        except ValueError:
            pass

    def _on_theme_change(self, choice: str) -> None:
        mode = "dark" if "Tối" in choice else ("light" if "Sáng" in choice else "system")
        self.config.set("theme", mode)
        ctk.set_appearance_mode(mode)

    def _handle_elevate_admin(self) -> None:
        if elevate_as_admin():
            self.on_quit_app()

    def _schedule_metrics_refresh(self) -> None:
        if self._metrics_job is not None:
            try:
                self.after_cancel(self._metrics_job)
            except Exception:
                pass
            self._metrics_job = None

        if not self.winfo_exists() or str(self.state()) == "withdrawn":
            return

        def _collect() -> None:
            try:
                cpu = psutil.cpu_percent(interval=0.1)
                ram = psutil.virtual_memory().percent
                spooler = self._printer_doctor.get_spooler_status() if sys.platform == "win32" else "Windows Only"
                online, _ = self._sys_repair.check_network_online()

                def _update_ui() -> None:
                    if not self.winfo_exists():
                        return
                    self._cpu_val.configure(
                        text=f"{cpu:.0f}%",
                        text_color=COLORS["danger"] if cpu >= 90 else COLORS["text_primary"],
                    )
                    self._ram_val.configure(
                        text=f"{ram:.0f}%",
                        text_color=COLORS["danger"] if ram >= 90 else COLORS["text_primary"],
                    )
                    sp_ok = spooler.lower() == "running"
                    self._spooler_val.configure(
                        text="Đang chạy" if sp_ok else spooler,
                        text_color=COLORS["success"] if sp_ok else COLORS["warning"],
                    )
                    self._net_val.configure(
                        text="Trực tuyến" if online else "Mất kết nối",
                        text_color=COLORS["success"] if online else COLORS["danger"],
                    )

                self.after(0, _update_ui)
            except Exception:
                pass

        threading.Thread(target=_collect, daemon=True).start()
        self._metrics_job = self.after(5000, self._schedule_metrics_refresh)
