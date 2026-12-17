"""Modern Enterprise CustomTkinter Dashboard for WinAutoFix AI v2.0."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import filedialog
from typing import Any, Callable

import customtkinter as ctk
import psutil

from core.ai_engine import AIEngine
from core.config_manager import ConfigManager
from core.deep_diagnostics import DeepDiagnostics, DeepScanReport
from core.enterprise_fix import EnterpriseRepair, check_system_proxy_status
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
from core.office_apps_fix import OfficeDoctor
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
    """Enterprise Control Panel (Overview, Deep Audit, Office/File Repair, System Tools, Logs, Settings)."""

    def __init__(
        self,
        master: Any,
        config: ConfigManager,
        on_quick_autofix: Callable[[], None],
        on_ai_capture_fix: Callable[..., None],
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
        self._office_doctor = OfficeDoctor()
        self._enterprise_repair = EnterpriseRepair()
        self._deep_diag = DeepDiagnostics()
        self._model_manager = model_manager or ModelManager(config)
        self._ai_engine = AIEngine(config, model_manager=self._model_manager)

        self._metrics_job: str | None = None
        self._tool_busy = False
        self._audit_busy = False
        self._office_busy = False
        self._last_deep_report: DeepScanReport | None = None
        self._selected_office_file: str = ""
        self._model_label_to_key: dict[str, str] = {}

        self.title("WinAutoFix AI Enterprise — Bảng điều khiển")
        self.configure(fg_color=COLORS["bg_app"])
        self.minsize(980, 660)
        self._center_window(1080, 720)
        self._apply_icon()

        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._pages: dict[str, ctk.CTkFrame] = {}
        self._active_tab: str | None = None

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
        self.deiconify()
        self.lift()
        self.focus_force()
        if tab and tab in self._pages:
            self._select_tab(tab)
        self._refresh_logs_view()
        self._schedule_metrics_refresh()

    def hide_to_tray(self) -> None:
        if self._metrics_job is not None:
            try:
                self.after_cancel(self._metrics_job)
            except Exception:
                pass
            self._metrics_job = None
        self.withdraw()

    # ------------------------------------------------------------------
    # Layout & Navigation (6 Clean Enterprise Tabs)
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        sidebar = ctk.CTkFrame(
            self,
            width=242,
            corner_radius=0,
            fg_color=COLORS["bg_sidebar"],
            border_width=1,
            border_color=COLORS["border"],
        )
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        brand_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand_frame.pack(fill="x", padx=18, pady=(20, 14))

        ctk.CTkLabel(
            brand_frame,
            text="⚡ WinAutoFix AI",
            font=(FONT_FAMILY, 19, "bold"),
            text_color=COLORS["accent"],
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            brand_frame,
            text=f"Enterprise v{self.config.get('version', '2.0.0')}",
            font=(FONT_FAMILY, 11, "bold"),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        nav_items = [
            ("overview", "🏠  Tổng quan & Sửa nhanh"),
            ("audit", "🔍  Quét sâu Doanh nghiệp"),
            ("office", "📊  Office & File Excel/Word"),
            ("tools", "🛠️  Công cụ Hệ thống"),
            ("logs", "📜  Lịch sử & Nhật ký"),
            ("settings", "⚙️  Cài đặt & AI Key"),
        ]
        for key, label in nav_items:
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                anchor="w",
                height=40,
                corner_radius=10,
                font=(FONT_FAMILY, 13, "bold"),
                fg_color="transparent",
                hover_color=COLORS["bg_card_alt"],
                text_color=COLORS["text_primary"],
                command=lambda k=key: self._select_tab(k),
            )
            btn.pack(fill="x", padx=12, pady=3)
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

        # Main Content Area
        content = ctk.CTkFrame(self, fg_color="transparent")
        content.grid(row=0, column=1, sticky="nsew", padx=20, pady=18)
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=1)

        self._pages["overview"] = self._build_overview_page(content)
        self._pages["audit"] = self._build_audit_page(content)
        self._pages["office"] = self._build_office_page(content)
        self._pages["tools"] = self._build_tools_page(content)
        self._pages["logs"] = self._build_logs_page(content)
        self._pages["settings"] = self._build_settings_page(content)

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
    # Tab 1: Overview & Quick AI Prompt Bar
    # ------------------------------------------------------------------

    def _build_overview_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Tổng quan Hệ thống Doanh nghiệp",
            font=(FONT_FAMILY, 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            page,
            text="Mô tả bất kỳ sự cố nào (kể cả lỗi không hiện trên màn hình) hoặc chạy Quét sâu song song chỉ trong ~3 giây.",
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        # Live metric cards row
        metrics_row = ctk.CTkFrame(page, fg_color="transparent")
        metrics_row.pack(fill="x", pady=(0, 14))
        for i in range(4):
            metrics_row.grid_columnconfigure(i, weight=1)

        self._cpu_val = self._create_metric_card(metrics_row, 0, "CPU", "--%", "Tải bộ xử lý")
        self._ram_val = self._create_metric_card(metrics_row, 1, "RAM", "--%", "Bộ nhớ đang dùng")
        self._spooler_val = self._create_metric_card(metrics_row, 2, "Print Spooler", "Đang kiểm tra", "Dịch vụ máy in")
        self._net_val = self._create_metric_card(metrics_row, 3, "Mạng & Proxy", "Đang kiểm tra", "Kết nối Internet")

        # Direct Inline AI Prompt Bar
        prompt_card = ctk.CTkFrame(
            page,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["purple"],
            corner_radius=12,
        )
        prompt_card.pack(fill="x", pady=(0, 16))

        ctk.CTkLabel(
            prompt_card,
            text="🤖 Nhập nhanh yêu cầu / mô tả lỗi cần AI kiểm tra & tự sửa (không cần lỗi phải hiện trên màn hình):",
            font=(FONT_FAMILY, 13, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 6))

        input_row = ctk.CTkFrame(prompt_card, fg_color="transparent")
        input_row.pack(fill="x", padx=16, pady=(0, 12))

        self._quick_prompt_entry = ctk.CTkEntry(
            input_row,
            placeholder_text="VD: File Excel báo cáo không mở được / Mạng bị chấm than vàng / Máy in Canon không in / Ứng dụng hay văng...",
            height=40,
            font=(FONT_FAMILY, 13),
        )
        self._quick_prompt_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._quick_prompt_entry.bind("<Return>", lambda _e: self._submit_quick_prompt())

        ctk.CTkButton(
            input_row,
            text="🚀 AI Quét & Sửa ngay",
            width=165,
            height=40,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["purple"],
            hover_color=COLORS["purple_hover"],
            text_color="#FFFFFF",
            command=self._submit_quick_prompt,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            input_row,
            text="Tùy chọn + File...",
            width=125,
            height=40,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=("gray80", "#334155"),
            hover_color=("gray70", "#475569"),
            text_color=COLORS["text_primary"],
            command=lambda: self.on_ai_capture_fix(initial_prompt=self._quick_prompt_entry.get().strip()),
        ).pack(side="left")

        # 2x2 Enterprise Action Cards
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
            "🔍 Quét sâu 10 Phân hệ (~3 giây)",
            "Quét song song Driver lỗi Device Manager, Proxy chết, Event Viewer 24h, BSOD, Disk SMART, Office & Dịch vụ Windows.",
            "Mở Quét sâu & Chấm điểm",
            COLORS["accent"],
            COLORS["accent_hover"],
            lambda: (self._select_tab("audit"), self._run_deep_audit_async()),
        )
        self._create_action_card(
            grid,
            0,
            1,
            "⚡ Quét sâu & Tự động sửa 1-Click",
            "Tự động phát hiện toàn bộ lỗi hệ thống, mạng/proxy, Office, máy in và thực thi phương án sửa chữa an toàn ngay lập tức.",
            "Chạy Auto-Fix 1-Click",
            COLORS["success"],
            "#15803D",
            self.on_quick_autofix,
        )
        self._create_action_card(
            grid,
            1,
            0,
            "📊 Sửa File Excel/Word & Bộ Office",
            "Gỡ chặn Zone.Identifier, sửa tệp .xlsx/.docx hỏng XML/calcChain (có sao lưu gốc), đóng tiến trình treo & dọn khóa ~$ .",
            "Mở Office & Sửa File",
            COLORS["teal"],
            COLORS["teal_hover"],
            lambda: self._select_tab("office"),
        )
        self._create_action_card(
            grid,
            1,
            1,
            "🖨️ Sửa Máy in chuyên sâu (Printer Doctor)",
            "Xóa sạch hàng đợi lệnh in kẹt, khôi phục cổng USB/WSD/TCP-IP Online, bắt lỗi phần cứng Canon LBP2900 E100 / kẹt giấy.",
            "Chạy Printer Doctor",
            COLORS["warning"],
            "#B45309",
            self.on_printer_doctor,
        )
        return page

    def _submit_quick_prompt(self) -> None:
        text = self._quick_prompt_entry.get().strip()
        if text:
            # User typed a specific problem -> run fast AI + Deep Scan directly (skip screenshot by default if Dashboard is focused)
            self.on_ai_capture_fix(
                initial_prompt=text,
                skip_dialog=True,
                include_screenshot=False,
                include_deep_scan=True,
                attached_file=None,
            )
        else:
            self.on_ai_capture_fix()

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
        ).pack(fill="x", padx=14, pady=(10, 2))
        val_lbl = ctk.CTkLabel(
            card, text=initial, font=(FONT_FAMILY, 19, "bold"), text_color=COLORS["text_primary"], anchor="w"
        )
        val_lbl.pack(fill="x", padx=14, pady=(0, 2))
        ctk.CTkLabel(
            card, text=subtitle, font=(FONT_FAMILY, 11), text_color=COLORS["text_secondary"], anchor="w"
        ).pack(fill="x", padx=14, pady=(0, 10))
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
        ).pack(fill="x", padx=16, pady=(14, 6))

        ctk.CTkLabel(
            card,
            text=desc,
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            justify="left",
            wraplength=340,
        ).pack(fill="x", padx=16, pady=(0, 12))

        ctk.CTkButton(
            card,
            text=btn_text,
            command=command,
            fg_color=btn_color,
            hover_color=btn_hover,
            text_color="#FFFFFF",
            font=(FONT_FAMILY, 13, "bold"),
            height=36,
            corner_radius=9,
        ).pack(side="bottom", fill="x", padx=16, pady=(0, 14))

    # ------------------------------------------------------------------
    # Tab 2: Deep Enterprise Audit (10 Parallel Subsystems + HTML Export)
    # ------------------------------------------------------------------

    def _build_audit_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            header,
            text="Quét sâu Toàn diện (10 Phân hệ Doanh nghiệp)",
            font=(FONT_FAMILY, 21, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(side="left")

        # Score & Action Bar Card
        bar = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        bar.pack(fill="x", pady=(0, 12))

        top_row = ctk.CTkFrame(bar, fg_color="transparent")
        top_row.pack(fill="x", padx=16, pady=(14, 8))

        self._audit_score_lbl = ctk.CTkLabel(
            top_row,
            text="Điểm sức khỏe: --/100",
            font=(FONT_FAMILY, 18, "bold"),
            text_color=COLORS["accent"],
            anchor="w",
        )
        self._audit_score_lbl.pack(side="left")

        btn_group = ctk.CTkFrame(top_row, fg_color="transparent")
        btn_group.pack(side="right")

        ctk.CTkButton(
            btn_group,
            text="🔍 Quét sâu ngay (~3s)",
            width=175,
            height=36,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=self._run_deep_audit_async,
        ).pack(side="left", padx=4)

        self._audit_fix_btn = ctk.CTkButton(
            btn_group,
            text="⚡ Tự động sửa tất cả lỗi",
            width=190,
            height=36,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["success"],
            hover_color="#15803D",
            state="disabled",
            command=self._run_audit_autofix_async,
        )
        self._audit_fix_btn.pack(side="left", padx=4)

        self._audit_export_btn = ctk.CTkButton(
            btn_group,
            text="📄 Xuất báo cáo HTML",
            width=165,
            height=36,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=("gray80", "#334155"),
            hover_color=("gray70", "#475569"),
            text_color=COLORS["text_primary"],
            state="disabled",
            command=self._export_audit_html,
        )
        self._audit_export_btn.pack(side="left", padx=(4, 0))

        self._audit_status_lbl = ctk.CTkLabel(
            bar,
            text="Bấm 'Quét sâu ngay' để kiểm tra song song: Proxy/Mạng/APIPA, Device Manager Driver, Event Viewer 24h (BSOD/Crash/DLL/Disk), Office, Máy in, SMART & Bảo mật.",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=760,
            justify="left",
        )
        self._audit_status_lbl.pack(fill="x", padx=16, pady=(0, 8))

        self._audit_progress = ctk.CTkProgressBar(bar, height=8, progress_color=COLORS["accent"])
        self._audit_progress.pack(fill="x", padx=16, pady=(0, 12))
        self._audit_progress.set(0.0)

        # Findings Output Console
        self._audit_console = ctk.CTkTextbox(
            page,
            font=(MONO_FONT, 12),
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
        )
        self._audit_console.pack(fill="both", expand=True)
        self._audit_console.insert(
            "1.0",
            "Chưa có dữ liệu quét sâu.\n"
            "Bấm '🔍 Quét sâu ngay (~3s)' để kiểm tra toàn diện 10 phân hệ trên máy tính này.\n",
        )
        self._audit_console.configure(state="disabled")
        return page

    def _set_audit_progress(self, pct: int, msg: str) -> None:
        clamped = max(0, min(100, int(pct)))

        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._audit_progress.set(clamped / 100.0)
            self._audit_status_lbl.configure(text=msg)

        self.after(0, _apply)

    def _render_deep_report(self, rep: DeepScanReport) -> None:
        score_col = (
            COLORS["success"]
            if rep.health_score >= 85
            else (COLORS["warning"] if rep.health_score >= 60 else COLORS["danger"])
        )
        self._audit_score_lbl.configure(
            text=f"Điểm sức khỏe: {rep.health_score}/100 ({rep.health_grade}) — {rep.scan_duration_sec:.1f}s",
            text_color=score_col,
        )
        fixable_count = sum(1 for f in rep.findings if f.auto_fixable)
        self._audit_fix_btn.configure(
            state="normal" if fixable_count > 0 else "disabled",
            text=f"⚡ Tự sửa {fixable_count} lỗi ngay" if fixable_count > 0 else "⚡ Không có lỗi cần tự sửa",
        )
        self._audit_export_btn.configure(state="normal")

        lines = [
            f"=== BÁO CÁO QUÉT SÂU HỆ THỐNG ({rep.hostname} | {rep.os_version}) ===",
            f"Thời lượng quét: {rep.scan_duration_sec:.2f}s | Điểm sức khỏe: {rep.health_score}/100 ({rep.health_grade})",
            f"CPU: {rep.cpu_percent:.0f}% | RAM: {rep.ram_percent:.0f}% ({rep.ram_used_gb:.1f}/{rep.ram_total_gb:.1f} GB) | "
            f"Internet: {'OK' if rep.network_online else 'LỖI'} | Spooler: {rep.spooler_status}",
            "=" * 92,
            "",
        ]
        if not rep.findings:
            lines.append("✅ TUYỆT VỜI! Không phát hiện lỗi tồn đọng trên 10 phân hệ kiểm tra.")
        else:
            sev_badge = {"critical": "🔴 NGHIÊM TRỌNG", "high": "🟠 CAO", "medium": "🔵 TRUNG BÌNH", "info": "🟢 THÔNG TIN"}
            for idx, f in enumerate(rep.findings, 1):
                tag = sev_badge.get(f.severity, f.severity.upper())
                auto_tag = "[Tự sửa được]" if f.auto_fixable else "[Cần kiểm tra tay / IT]"
                lines.append(f"{idx}. {tag} [{f.category.upper()}] {auto_tag}")
                lines.append(f"   Vấn đề : {f.title}")
                lines.append(f"   Chi tiết: {f.detail}")
                if f.manual_guidance:
                    lines.append(f"   Gợi ý  : {f.manual_guidance}")
                lines.append("")

        if rep.actions_taken:
            lines.append("-" * 92)
            lines.append("✅ CÁC HÀNH ĐỘNG ĐÃ TỰ ĐỘNG XỬ LÝ:")
            lines.extend(f"  • {a}" for a in rep.actions_taken)

        self._audit_console.configure(state="normal")
        self._audit_console.delete("1.0", "end")
        self._audit_console.insert("1.0", "\n".join(lines))
        self._audit_console.configure(state="disabled")

    def _run_deep_audit_async(self) -> None:
        if self._audit_busy:
            return
        self._audit_busy = True
        self._set_audit_progress(5, "Đang chạy song song 10 bộ kiểm tra chuyên sâu...")

        def _worker() -> None:
            try:
                rep = self._deep_diag.run_fast_scan(progress_cb=self._set_audit_progress)
                self._last_deep_report = rep
                self.after(0, lambda: self._render_deep_report(rep))
            except Exception as exc:
                self._set_audit_progress(0, f"Lỗi quét sâu: {exc}")
            finally:
                self._audit_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _run_audit_autofix_async(self) -> None:
        if self._audit_busy or not self._last_deep_report:
            return
        self._audit_busy = True
        rep = self._last_deep_report

        def _worker() -> None:
            try:
                self._deep_diag.auto_fix_findings(rep, progress_cb=self._set_audit_progress)
                self.after(0, lambda: self._render_deep_report(rep))
            except Exception as exc:
                self._set_audit_progress(0, f"Lỗi khi tự động sửa: {exc}")
            finally:
                self._audit_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _export_audit_html(self) -> None:
        if not self._last_deep_report:
            return
        path = self._enterprise_repair.export_html_report(self._last_deep_report)
        self._audit_status_lbl.configure(text=f"✅ Đã xuất báo cáo IT HTML tại: {path}")
        try:
            if sys.platform == "win32":
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Tab 3: Office & Excel / Word / PowerPoint File Repair
    # ------------------------------------------------------------------

    def _build_office_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Sửa lỗi Microsoft Office & Tệp Excel / Word / PowerPoint",
            font=(FONT_FAMILY, 21, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            page,
            text="Chẩn đoán cấu trúc OOXML, gỡ chặn Zone.Identifier (Protected View), lọc XML hỏng, dọn calcChain.xml và sửa bộ Office toàn diện.",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 12))

        # Card 1: Individual File Repair
        file_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        file_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            file_card,
            text="📄 1. Kiểm tra & Tự động Sửa tệp Excel / Word / PowerPoint bị lỗi",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 8))

        pick_row = ctk.CTkFrame(file_card, fg_color="transparent")
        pick_row.pack(fill="x", padx=16, pady=(0, 10))

        self._office_file_entry = ctk.CTkEntry(
            pick_row,
            placeholder_text="Chọn tệp .xlsx, .xlsm, .docx, .docm, .pptx đang báo lỗi hoặc không mở được...",
            height=36,
            font=(FONT_FAMILY, 12),
        )
        self._office_file_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            pick_row,
            text="📂 Chọn tệp...",
            width=120,
            height=36,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=("gray80", "#334155"),
            hover_color=("gray70", "#475569"),
            text_color=COLORS["text_primary"],
            command=self._pick_office_file,
        ).pack(side="left")

        file_btns = ctk.CTkFrame(file_card, fg_color="transparent")
        file_btns.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            file_btns,
            text="🔎 Kiểm tra lỗi cấu trúc tệp",
            width=210,
            height=36,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=lambda: self._run_office_file_task(repair=False),
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            file_btns,
            text="🛠️ Sao lưu gốc & Tự động Sửa tệp",
            width=245,
            height=36,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["teal"],
            hover_color=COLORS["teal_hover"],
            command=lambda: self._run_office_file_task(repair=True),
        ).pack(side="left")

        # Card 2: Whole Office Suite Repair
        suite_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        suite_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            suite_card,
            text="💼 2. Sửa lỗi bộ ứng dụng Microsoft Office (Word, Excel, PowerPoint, Outlook)",
            font=(FONT_FAMILY, 14, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 8))

        suite_btns = ctk.CTkFrame(suite_card, fg_color="transparent")
        suite_btns.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            suite_btns,
            text="⚡ Sửa lỗi Office toàn diện (Zombie / Khóa ~$ / Cache / Add-in)",
            height=38,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["success"],
            hover_color="#15803D",
            command=self._run_office_suite_repair,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            suite_btns,
            text="🔧 Mở Microsoft Office Quick Repair",
            height=38,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=COLORS["purple"],
            hover_color=COLORS["purple_hover"],
            command=self._launch_office_quick_repair,
        ).pack(side="left")

        # Output Console + Progress
        out_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        out_card.pack(fill="both", expand=True)

        self._office_status_lbl = ctk.CTkLabel(
            out_card, text="Sẵn sàng kiểm tra & sửa lỗi Office.", font=(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["text_primary"], anchor="w",
        )
        self._office_status_lbl.pack(fill="x", padx=14, pady=(10, 4))

        self._office_progress = ctk.CTkProgressBar(out_card, height=8, progress_color=COLORS["teal"])
        self._office_progress.pack(fill="x", padx=14, pady=(0, 8))
        self._office_progress.set(0.0)

        self._office_console = ctk.CTkTextbox(
            out_card, font=(MONO_FONT, 12), fg_color=COLORS["bg_card_alt"], corner_radius=8
        )
        self._office_console.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self._office_console.insert(
            "1.0",
            "Chọn tệp Excel/Word/PowerPoint bị lỗi ở mục 1 hoặc chạy 'Sửa lỗi Office toàn diện' ở mục 2.\n"
            "Mọi thao tác sửa tệp đều tự động tạo bản sao lưu gốc (.backup_...) trước khi can thiệp!\n",
        )
        self._office_console.configure(state="disabled")
        return page

    def _pick_office_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Chọn tệp Excel / Word / PowerPoint bị lỗi",
            filetypes=[
                ("Microsoft Office Files", "*.xlsx *.xlsm *.xls *.docx *.docm *.doc *.pptx *.pptm *.ppt"),
                ("All Files", "*.*"),
            ],
        )
        if path:
            self._selected_office_file = path
            self._office_file_entry.delete(0, "end")
            self._office_file_entry.insert(0, path)

    def _set_office_progress(self, pct: int, msg: str) -> None:
        clamped = max(0, min(100, int(pct)))

        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._office_progress.set(clamped / 100.0)
            self._office_status_lbl.configure(text=msg)

        self.after(0, _apply)

    def _set_office_console(self, text: str) -> None:
        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._office_console.configure(state="normal")
            self._office_console.delete("1.0", "end")
            self._office_console.insert("1.0", text)
            self._office_console.configure(state="disabled")

        self.after(0, _apply)

    def _run_office_file_task(self, repair: bool) -> None:
        fpath = self._office_file_entry.get().strip()
        if not fpath:
            self._set_office_console("⚠️ Vui lòng chọn một tệp Excel/Word/PowerPoint trước.")
            return
        if self._office_busy:
            return
        self._office_busy = True

        def _worker() -> None:
            try:
                rep = (
                    self._office_doctor.repair_office_file(fpath, progress_cb=self._set_office_progress)
                    if repair
                    else self._office_doctor.inspect_office_file(fpath)
                )
                lines = [
                    f"Tệp tin: {rep.file_path}",
                    f"Kết luận: {rep.summary}",
                    "",
                ]
                if rep.issues:
                    lines.append("🔍 Các vấn đề phát hiện:")
                    lines.extend(f"  • {i}" for i in rep.issues)
                    lines.append("")
                if rep.actions_taken:
                    lines.append("✅ Hành động đã thực hiện:")
                    lines.extend(f"  • {a}" for a in rep.actions_taken)
                if rep.repaired_path:
                    lines.append(f"\n📁 Đường dẫn tệp đã sửa: {rep.repaired_path}")
                if rep.rescued_text_path:
                    lines.append(f"🆘 Dữ liệu chữ cứu hộ: {rep.rescued_text_path}")
                self._set_office_console("\n".join(lines))
                self._set_office_progress(100, "Hoàn tất xử lý tệp Office.")
            except Exception as exc:
                self._set_office_console(f"❌ Lỗi xử lý tệp: {exc}")
                self._set_office_progress(0, "Gặp lỗi.")
            finally:
                self._office_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _run_office_suite_repair(self) -> None:
        if self._office_busy:
            return
        self._office_busy = True

        def _worker() -> None:
            try:
                rep = self._office_doctor.fix_office_suite_health(progress_cb=self._set_office_progress)
                lines = [f"Kết luận: {rep.summary}", ""]
                if rep.issues_found:
                    lines.append("🔍 Vấn đề phát hiện:")
                    lines.extend(f"  • {i}" for i in rep.issues_found)
                    lines.append("")
                if rep.actions_taken:
                    lines.append("✅ Đã thực hiện:")
                    lines.extend(f"  • {a}" for a in rep.actions_taken)
                if rep.warnings:
                    lines.append("\n⚠️ Lưu ý:")
                    lines.extend(f"  • {w}" for w in rep.warnings)
                self._set_office_console("\n".join(lines))
            except Exception as exc:
                self._set_office_console(f"❌ Lỗi sửa Office: {exc}")
            finally:
                self._office_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _launch_office_quick_repair(self) -> None:
        ok, msg = self._office_doctor.launch_office_quick_repair()
        self._set_office_console(("✅ " if ok else "⚠️ ") + msg)

    # ------------------------------------------------------------------
    # Tab 4: Expanded Enterprise System & Network Repair Tools (12 Tools)
    # ------------------------------------------------------------------

    def _build_tools_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Công cụ Hệ thống & Doanh nghiệp (Chạy ẩn hoàn toàn)",
            font=(FONT_FAMILY, 21, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            page,
            text="Bộ 12 công cụ sửa lỗi chuyên sâu cho Windows, Mạng, Proxy, Driver, Windows Update, Máy in & Bảo toàn dữ liệu.",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 12))

        btn_grid = ctk.CTkFrame(page, fg_color="transparent")
        btn_grid.pack(fill="x", pady=(0, 12))
        for c in range(2):
            btn_grid.grid_columnconfigure(c, weight=1)

        tools = [
            ("🖨️ Printer Doctor (Spooler + Cổng + Phần cứng)", self._tool_printer_doctor),
            ("🌐 Reset Mạng & DNS (FlushDNS + Winsock + IP)", self._tool_reset_network),
            ("🔓 Gỡ Proxy Windows bị kẹt / chết (Sửa mất mạng)", self._tool_fix_proxy),
            ("🔄 Sửa lỗi Windows Update (SoftwareDistribution)", self._tool_fix_winupdate),
            ("🔊 Sửa Âm thanh & Quét Driver (Device Manager)", self._tool_fix_audio_drivers),
            ("🏢 Đồng bộ giờ, Windows Installer & Chia sẻ LAN", self._tool_fix_enterprise_services),
            ("🧹 Dọn file tạm (%TEMP%, Windows\\Temp, Prefetch)", self._tool_clean_temp),
            ("🖥️ Khởi động lại Taskbar (explorer.exe)", self._tool_restart_explorer),
            ("🔧 Sửa tệp hệ thống Windows (sfc /scannow)", self._tool_run_sfc),
            ("💿 Khôi phục ảnh Windows (DISM RestoreHealth)", self._tool_run_dism),
            ("🛡️ Tạo Điểm khôi phục (System Restore Point)", self._tool_create_restore_point),
            ("📈 Kiểm tra tiến trình nặng & cửa sổ treo", self._tool_check_processes),
        ]

        for idx, (label, fn) in enumerate(tools):
            r, c = divmod(idx, 2)
            ctk.CTkButton(
                btn_grid,
                text=label,
                command=fn,
                anchor="w",
                height=38,
                corner_radius=9,
                font=(FONT_FAMILY, 12, "bold"),
                fg_color=COLORS["bg_card"],
                hover_color=COLORS["bg_card_alt"],
                border_width=1,
                border_color=COLORS["border"],
                text_color=COLORS["text_primary"],
            ).grid(row=r, column=c, sticky="ew", padx=(0 if c == 0 else 5, 0 if c == 1 else 5), pady=4)

        out_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        out_card.pack(fill="both", expand=True)

        top_bar = ctk.CTkFrame(out_card, fg_color="transparent")
        top_bar.pack(fill="x", padx=14, pady=(10, 4))

        self._tool_status_lbl = ctk.CTkLabel(
            top_bar, text="Sẵn sàng thực thi công cụ.", font=(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["text_primary"], anchor="w",
        )
        self._tool_status_lbl.pack(side="left", fill="x", expand=True)

        self._tool_pct_lbl = ctk.CTkLabel(top_bar, text="0%", font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["accent"])
        self._tool_pct_lbl.pack(side="right")

        self._tool_progress = ctk.CTkProgressBar(out_card, height=8, progress_color=COLORS["accent"])
        self._tool_progress.pack(fill="x", padx=14, pady=(0, 8))
        self._tool_progress.set(0.0)

        self._tool_console = ctk.CTkTextbox(out_card, font=(MONO_FONT, 12), fg_color=COLORS["bg_card_alt"], corner_radius=8)
        self._tool_console.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self._tool_console.insert("1.0", "Chọn một công cụ doanh nghiệp phía trên để thực thi...\n")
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
        self._set_tool_output(f"▶ Bắt đầu: {title}\n" + "-" * 65, append=False)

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
            lines.extend(f"  • {a}" for a in rep.actions_taken)
            if rep.hardware_errors:
                lines.append("\n⚠️ LỖI PHẦN CỨNG PHÁT HIỆN:")
                for hw in rep.hardware_errors:
                    lines.append(f"  [{hw.code}] {hw.title}\n  Nguyên nhân: {hw.root_cause}")
                    lines.extend(f"    {s}" for s in hw.manual_steps)
            return "\n".join(lines)

        self._run_tool_async("Printer Doctor", _work)

    def _tool_reset_network(self) -> None:
        self._run_tool_async(
            "Reset Mạng & DNS",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._sys_repair.reset_network_and_dns(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_fix_proxy(self) -> None:
        self._run_tool_async(
            "Gỡ Proxy Windows bị kẹt",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._enterprise_repair.fix_dead_proxy(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_fix_winupdate(self) -> None:
        self._run_tool_async(
            "Sửa Windows Update",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._enterprise_repair.repair_windows_update(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_fix_audio_drivers(self) -> None:
        self._run_tool_async(
            "Sửa Âm thanh & Driver PnP",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._enterprise_repair.repair_audio_and_drivers(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_fix_enterprise_services(self) -> None:
        self._run_tool_async(
            "Dịch vụ Thời gian, Installer & LAN/SMB",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._enterprise_repair.repair_enterprise_services(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_clean_temp(self) -> None:
        self._run_tool_async(
            "Dọn tệp tin tạm",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._sys_repair.clean_temp_files(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_restart_explorer(self) -> None:
        self._run_tool_async(
            "Khởi động lại Explorer",
            lambda: self._sys_repair.restart_explorer(progress_cb=self._set_tool_progress).summary,
        )

    def _tool_run_sfc(self) -> None:
        self._run_tool_async(
            "SFC /scannow",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._sys_repair.repair_system_files_sfc(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_run_dism(self) -> None:
        self._run_tool_async(
            "DISM RestoreHealth",
            lambda: (lambda r: "\n".join([r.summary, "", *r.details]))(
                self._sys_repair.repair_system_image_dism(progress_cb=self._set_tool_progress)
            ),
        )

    def _tool_create_restore_point(self) -> None:
        self._run_tool_async(
            "Tạo System Restore Point",
            lambda: self._enterprise_repair.create_restore_point().summary,
        )

    def _tool_check_processes(self) -> None:
        def _work() -> str:
            self._set_tool_progress(45, "Đang đo CPU, RAM và kiểm tra cửa sổ bị treo...")
            alert = self._sys_repair.check_high_resource_processes()
            lines = [
                f"CPU tổng: {alert.cpu_percent}% | RAM tổng: {alert.ram_percent}% ({alert.ram_used_gb}/{alert.ram_total_gb} GB)",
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

        self._run_tool_async("Kiểm tra tài nguyên CPU/RAM & Ứng dụng treo", _work)

    # ------------------------------------------------------------------
    # Tab 5: Logs Viewer (logs/autofix.log)
    # ------------------------------------------------------------------

    def _build_logs_page(self, parent: Any) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Lịch sử & Nhật ký sửa lỗi (logs/autofix.log)",
            font=(FONT_FAMILY, 20, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        toolbar = ctk.CTkFrame(page, fg_color="transparent")
        toolbar.pack(fill="x", pady=(0, 10))

        self._log_search_var = ctk.StringVar()
        search_entry = ctk.CTkEntry(
            toolbar,
            textvariable=self._log_search_var,
            placeholder_text="Lọc nhật ký theo từ khóa (Spooler, Office, Proxy, AI, SAFETY)...",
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
            page, font=(MONO_FONT, 12), fg_color=COLORS["bg_card"],
            border_width=1, border_color=COLORS["border"], corner_radius=12,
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
    # Tab 6: Settings (Multi-Model AI, Quota Monitor, Autostart, Theme)
    # ------------------------------------------------------------------

    def _build_settings_page(self, parent: Any) -> ctk.CTkFrame:
        wrapper = ctk.CTkFrame(parent, fg_color="transparent")
        page = ctk.CTkScrollableFrame(wrapper, fg_color="transparent")
        page.pack(fill="both", expand=True)

        ctk.CTkLabel(
            page,
            text="Cài đặt WinAutoFix AI Enterprise",
            font=(FONT_FAMILY, 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        # --- Card 1: Gemini AI & Multi-Model Auto-Failover ---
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
            btn_row, text="💾 Lưu API Key", height=36, width=135, font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], command=self._save_api_key,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row, text="🔌 Kiểm tra kết nối AI", height=36, width=165, font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["purple"], hover_color=COLORS["purple_hover"], command=self._test_api_key_async,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row, text="🔄 Đồng bộ Model từ API", height=36, width=185, font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["success"], hover_color="#15803D", command=self._sync_models_async,
        ).pack(side="left")

        self._api_status_lbl = ctk.CTkLabel(
            ai_card,
            text="Lấy API Key miễn phí tại: https://aistudio.google.com/apikey",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=700,
            justify="left",
        )
        self._api_status_lbl.pack(fill="x", padx=18, pady=(4, 12))

        mode_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        mode_row.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            mode_row, text="Chế độ chọn Model:", font=(FONT_FAMILY, 13, "bold"), text_color=COLORS["text_primary"]
        ).pack(side="left")

        cur_mode = self.config.get("model_selection_mode", MODE_AUTO_BALANCED)
        self._model_mode_menu = ctk.CTkOptionMenu(
            mode_row, values=list(MODEL_MODE_LABELS.values()), command=self._on_model_mode_change, width=370
        )
        self._model_mode_menu.set(MODEL_MODE_LABELS.get(cur_mode, MODEL_MODE_LABELS[MODE_AUTO_BALANCED]))
        self._model_mode_menu.pack(side="right")

        model_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        model_row.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            model_row, text="Model ưu tiên (khi chọn thủ công):", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")

        self._model_menu = ctk.CTkOptionMenu(
            model_row, values=["Đang tải..."], command=self._on_preferred_model_change, width=370
        )
        self._model_menu.pack(side="right")
        self._reload_model_dropdown()

        self._auto_fallback_var = ctk.BooleanVar(value=bool(self.config.get("auto_model_fallback", True)))
        ctk.CTkSwitch(
            ai_card,
            text="Tự động kiểm tra hạn mức & chuyển sang model khác khi chạm RPM/RPD (429) hoặc quá tải (503)",
            variable=self._auto_fallback_var,
            command=self._on_toggle_auto_fallback,
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=(2, 10))

        cap_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        cap_row.pack(fill="x", padx=18, pady=(0, 12))
        ctk.CTkLabel(
            cap_row, text="Chế độ chụp ảnh AI mặc định:", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")
        cap_labels = {"active_window": "Cửa sổ lỗi đang mở (Khuyên dùng)", "full_screen": "Toàn màn hình"}
        current_cap = cap_labels.get(self.config.get("capture_mode", "active_window"), cap_labels["active_window"])
        self._cap_menu = ctk.CTkOptionMenu(
            cap_row, values=list(cap_labels.values()), command=self._on_capture_mode_change, width=370
        )
        self._cap_menu.set(current_cap)
        self._cap_menu.pack(side="right")

        quota_header = ctk.CTkFrame(ai_card, fg_color="transparent")
        quota_header.pack(fill="x", padx=18, pady=(4, 6))
        ctk.CTkLabel(
            quota_header, text="📊 Trạng thái & Hạn mức các Model khả dụng (RPM / RPD):",
            font=(FONT_FAMILY, 13, "bold"), text_color=COLORS["text_primary"], anchor="w",
        ).pack(side="left")
        ctk.CTkButton(
            quota_header, text="Xóa chờ (Cooldown)", width=135, height=28, font=(FONT_FAMILY, 11),
            fg_color=("gray80", "#334155"), hover_color=("gray70", "#475569"), text_color=COLORS["text_primary"],
            command=self._reset_model_cooldowns,
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            quota_header, text="Làm mới", width=80, height=28, font=(FONT_FAMILY, 11, "bold"),
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], command=self._refresh_model_quota_view,
        ).pack(side="right")

        self._quota_textbox = ctk.CTkTextbox(
            ai_card, height=185, font=(MONO_FONT, 11), fg_color=COLORS["bg_card_alt"],
            border_width=1, border_color=COLORS["border"], corner_radius=8,
        )
        self._quota_textbox.pack(fill="x", padx=18, pady=(0, 16))
        self._refresh_model_quota_view()

        # --- Card 2: System & Monitoring ---
        sys_card = ctk.CTkFrame(
            page, fg_color=COLORS["bg_card"], border_width=1, border_color=COLORS["border"], corner_radius=12
        )
        sys_card.pack(fill="x", pady=(0, 14))

        ctk.CTkLabel(
            sys_card, text="🖥️ Hệ thống & Giám sát ngầm", font=(FONT_FAMILY, 15, "bold"),
            text_color=COLORS["text_primary"], anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        self._autostart_var = ctk.BooleanVar(value=self.config.is_auto_start_enabled())
        ctk.CTkSwitch(
            sys_card, text="Tự khởi động cùng Windows (Registry Run - chạy ẩn dưới khay hệ thống)",
            variable=self._autostart_var, command=self._on_toggle_autostart, font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        self._monitor_var = ctk.BooleanVar(value=bool(self.config.get("background_monitoring", True)))
        ctk.CTkSwitch(
            sys_card, text="Bật giám sát ngầm tự động (Print Spooler, lỗi phần cứng máy in, CPU/RAM >90%)",
            variable=self._monitor_var, command=self._on_toggle_monitor, font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        self._notify_var = ctk.BooleanVar(value=bool(self.config.get("notify_on_auto_fix", True)))
        ctk.CTkSwitch(
            sys_card, text="Hiển thị thông báo khay hệ thống khi tự động sửa lỗi",
            variable=self._notify_var, command=lambda: self.config.set("notify_on_auto_fix", self._notify_var.get()),
            font=(FONT_FAMILY, 13),
        ).pack(fill="x", padx=18, pady=6)

        interval_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        interval_row.pack(fill="x", padx=18, pady=(8, 10))
        ctk.CTkLabel(
            interval_row, text="Chu kỳ quét giám sát ngầm:", font=(FONT_FAMILY, 13), text_color=COLORS["text_primary"]
        ).pack(side="left")
        interval_menu = ctk.CTkOptionMenu(
            interval_row, values=["30 giây", "60 giây", "120 giây", "300 giây"], command=self._on_interval_change, width=150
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
            theme_row, values=list(theme_map.values()), command=self._on_theme_change, width=150
        )
        theme_menu.set(theme_map.get(self.config.get("theme", "dark"), "Tối (Dark)"))
        theme_menu.pack(side="right")

        self._settings_msg_lbl = ctk.CTkLabel(
            page, text="", font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["success"], anchor="w"
        )
        self._settings_msg_lbl.pack(fill="x", pady=(0, 8))

        return wrapper

    # ------------------------------------------------------------------
    # Settings & Metrics Callbacks
    # ------------------------------------------------------------------

    def _toggle_api_key_visibility(self) -> None:
        self._key_visible = not self._key_visible
        self._api_key_entry.configure(show="" if self._key_visible else "•")
        self._toggle_key_btn.configure(text="Ẩn" if self._key_visible else "Hiện")

    def _save_api_key(self) -> None:
        ok = self.config.set_api_key(self._api_key_entry.get())
        self._api_status_lbl.configure(
            text="✅ Đã lưu và mã hóa Gemini API Key an toàn trên máy!" if ok else "❌ Không thể lưu config.json.",
            text_color=COLORS["success"] if ok else COLORS["danger"],
        )

    def _test_api_key_async(self) -> None:
        key = self._api_key_entry.get().strip()
        self._api_status_lbl.configure(text="⏳ Đang đồng bộ & kiểm tra kết nối tới các model AI...", text_color=COLORS["accent"])

        def _worker() -> None:
            ok, msg = self._ai_engine.test_api_key(key)

            def _apply() -> None:
                if not self.winfo_exists():
                    return
                self._api_status_lbl.configure(
                    text=("✅ " if ok else "❌ ") + msg,
                    text_color=COLORS["success"] if ok else COLORS["danger"],
                )
                self._reload_model_dropdown()
                self._refresh_model_quota_view()

            self.after(0, _apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _sync_models_async(self) -> None:
        key = self._api_key_entry.get().strip() or self.config.get_api_key()
        self._api_status_lbl.configure(text="⏳ Đang tải danh sách model khả dụng từ Google AI API...", text_color=COLORS["accent"])

        def _worker() -> None:
            ok, msg, _ = self._model_manager.sync_models_from_api(key)

            def _apply() -> None:
                if not self.winfo_exists():
                    return
                self._api_status_lbl.configure(
                    text=("✅ " if ok else "❌ ") + msg,
                    text_color=COLORS["success"] if ok else COLORS["danger"],
                )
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
        self.config.set("model_selection_mode", reverse_map.get(choice, MODE_AUTO_BALANCED))
        self._settings_msg_lbl.configure(text=f"✅ Đã chuyển chế độ chọn Model: {choice}", text_color=COLORS["success"])
        self._refresh_model_quota_view()

    def _on_preferred_model_change(self, choice: str) -> None:
        key = self._model_label_to_key.get(choice)
        if key:
            self.config.set("gemini_model", key)
            self._settings_msg_lbl.configure(text=f"✅ Đã đặt Model ưu tiên: {choice}", text_color=COLORS["success"])
            self._refresh_model_quota_view()

    def _on_toggle_auto_fallback(self) -> None:
        enabled = self._auto_fallback_var.get()
        self.config.set("auto_model_fallback", enabled)
        self._settings_msg_lbl.configure(
            text="✅ Đã bật tự động chuyển model khi hết hạn mức." if enabled else "⚠️ Đã tắt tự động chuyển model dự phòng.",
            text_color=COLORS["success"] if enabled else COLORS["warning"],
        )

    def _reset_model_cooldowns(self) -> None:
        self._model_manager.reset_cooldowns()
        self._refresh_model_quota_view()
        self._settings_msg_lbl.configure(text="✅ Đã xóa toàn bộ trạng thái chờ (cooldown).", text_color=COLORS["success"])

    def _refresh_model_quota_view(self) -> None:
        if not hasattr(self, "_quota_textbox") or not self.winfo_exists():
            return
        rows = self._model_manager.get_quota_status_rows()
        chain = [m.display_name for m in self._model_manager.get_candidate_chain(require_vision=True)[:4]]

        lines = [
            f"Thứ tự ưu tiên hiện tại: {' -> '.join(chain)}",
            "-" * 90,
            f"{'Model':<24} {'RPM':<8} {'RPD/ngày':<12} {'API':<6} {'Trạng thái'}",
            "-" * 90,
        ]
        for r in rows:
            rpd_lim = f"{r['rpd_limit']/1000:.1f}K" if r["rpd_limit"] >= 1000 else str(r["rpd_limit"])
            rpm_str = f"{r['rpm_used']}/{r['rpm_limit']}"
            rpd_str = f"{r['rpd_used']}/{rpd_lim}"
            api_mark = "OK" if r["verified"] is True else ("--" if r["verified"] is None else "N/A")
            icon = "✅" if r["available"] else "⏳"
            lines.append(f"{r['display_name'][:23]:<24} {rpm_str:<8} {rpd_str:<12} {api_mark:<6} {icon} {r['status']}")

        self._quota_textbox.configure(state="normal")
        self._quota_textbox.delete("1.0", "end")
        self._quota_textbox.insert("1.0", "\n".join(lines))
        self._quota_textbox.configure(state="disabled")

    def _on_capture_mode_change(self, choice: str) -> None:
        self.config.set("capture_mode", "active_window" if "Cửa sổ" in choice else "full_screen")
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
                proxy = check_system_proxy_status()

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
                    if proxy.get("is_dead"):
                        self._net_val.configure(text="Lỗi Proxy!", text_color=COLORS["danger"])
                    else:
                        self._net_val.configure(
                            text="Trực tuyến" if online else "Mất kết nối",
                            text_color=COLORS["success"] if online else COLORS["danger"],
                        )

                self.after(0, _update_ui)
            except Exception:
                pass

        threading.Thread(target=_collect, daemon=True).start()
        self._metrics_job = self.after(5000, self._schedule_metrics_refresh)
