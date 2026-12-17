"""Modern CustomTkinter popups: AIScanRequestDialog, ProgressDialog, TwoStepConfirmDialog, and DiagnosisPopup."""

from __future__ import annotations

import threading
from pathlib import Path
from tkinter import filedialog
from typing import Any, Callable

import customtkinter as ctk

from core.logger import get_resource_dir
from ui.theme import CATEGORY_BADGES, COLORS, FONT_FAMILY, MONO_FONT


def _apply_window_icon(window: ctk.CTkToplevel) -> None:
    """Apply bundled app.ico to a CustomTkinter Toplevel window on Windows."""
    ico = get_resource_dir() / "assets" / "app.ico"
    if ico.exists():
        try:
            window.after(150, lambda: window.iconbitmap(str(ico)))
        except Exception:
            pass


def _center_window(window: ctk.CTkToplevel, width: int, height: int) -> None:
    window.update_idletasks()
    sw = window.winfo_screenwidth()
    sh = window.winfo_screenheight()
    x = max(0, (sw - width) // 2)
    y = max(0, (sh - height) // 2)
    window.geometry(f"{width}x{height}+{x}+{y}")


# ---------------------------------------------------------------------------
# 1. Pre-Scan AI Request Dialog (User Prompt + Optional Screenshot + File)
# ---------------------------------------------------------------------------

QUICK_ISSUE_CHIPS: list[tuple[str, str]] = [
    ("Excel/Word không mở được", "Tệp Excel/Word bị lỗi không mở được, treo hoặc báo file corrupt."),
    ("Máy in kẹt / Không in được", "Máy in không nhận lệnh in, bị Offline hoặc kẹt hàng đợi Spooler."),
    ("Mất mạng / Chấm than vàng", "Máy mất kết nối Internet, lỗi DNS hoặc không vào được web/mạng nội bộ."),
    ("Máy chậm / Treo ứng dụng", "Windows chạy rất chậm, CPU/RAM cao hoặc phần mềm hay bị treo Not Responding."),
    ("Thiếu DLL / Không cài được app", "Phần mềm báo lỗi văng ứng dụng, thiếu MSVCP/VCRUNTIME DLL hoặc lỗi cài đặt."),
    ("Âm thanh / Driver lỗi", "Máy mất âm thanh hoặc có thiết bị phần cứng báo lỗi chấm than vàng trong Device Manager."),
]


class AIScanRequestDialog(ctk.CTkToplevel):
    """Pre-scan prompt modal letting users describe hidden errors, attach broken files, and pick scan scope."""

    def __init__(
        self,
        master: Any,
        on_submit: Callable[[str, bool, bool, str | None], None],
        initial_prompt: str = "",
    ) -> None:
        super().__init__(master)
        self._on_submit = on_submit
        self._attached_file: str | None = None

        self.title("WinAutoFix AI — Mô tả lỗi & Tùy chọn quét AI")
        self.configure(fg_color=COLORS["bg_app"])
        self.resizable(False, False)
        self.attributes("-topmost", True)
        _apply_window_icon(self)
        _center_window(self, 680, 520)

        card = ctk.CTkFrame(self, fg_color=COLORS["bg_card"], corner_radius=14)
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text="🤖 AI Chẩn đoán & Tự động Sửa lỗi Doanh nghiệp",
            font=(FONT_FAMILY, 17, "bold"),
            text_color=COLORS["accent"],
            anchor="w",
        ).pack(fill="x", padx=20, pady=(16, 4))

        ctk.CTkLabel(
            card,
            text="Nhập mô tả lỗi bạn đang gặp (kể cả lỗi không hiển thị trên màn hình) hoặc để trống để AI tự quét toàn bộ hệ thống & chụp màn hình:",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=610,
            justify="left",
        ).pack(fill="x", padx=20, pady=(0, 10))

        # Quick Chips (2 rows x 3 cols)
        chips_frame = ctk.CTkFrame(card, fg_color="transparent")
        chips_frame.pack(fill="x", padx=20, pady=(0, 8))
        for c in range(3):
            chips_frame.grid_columnconfigure(c, weight=1)

        for idx, (label, template) in enumerate(QUICK_ISSUE_CHIPS):
            r, c = divmod(idx, 3)
            ctk.CTkButton(
                chips_frame,
                text=label,
                height=28,
                corner_radius=8,
                font=(FONT_FAMILY, 11),
                fg_color=COLORS["bg_card_alt"],
                hover_color=COLORS["border"],
                border_width=1,
                border_color=COLORS["border"],
                text_color=COLORS["text_primary"],
                command=lambda t=template: self._insert_chip(t),
            ).grid(row=r, column=c, sticky="ew", padx=3, pady=3)

        # Prompt Textbox
        self._prompt_box = ctk.CTkTextbox(
            card,
            height=115,
            font=(FONT_FAMILY, 13),
            fg_color=COLORS["bg_card_alt"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=10,
        )
        self._prompt_box.pack(fill="x", padx=20, pady=(4, 10))
        if initial_prompt:
            self._prompt_box.insert("1.0", initial_prompt)

        # Optional File Attachment Row (Excel/Word/Log)
        file_row = ctk.CTkFrame(card, fg_color=COLORS["bg_card_alt"], corner_radius=8)
        file_row.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkButton(
            file_row,
            text="📎 Đính kèm tệp lỗi (Excel/Word/Log)",
            width=235,
            height=32,
            font=(FONT_FAMILY, 12, "bold"),
            fg_color=COLORS["teal"],
            hover_color=COLORS["teal_hover"],
            command=self._pick_file,
        ).pack(side="left", padx=8, pady=7)

        self._file_lbl = ctk.CTkLabel(
            file_row,
            text="Chưa đính kèm tệp (tùy chọn)",
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self._file_lbl.pack(side="left", fill="x", expand=True, padx=6)

        self._clear_file_btn = ctk.CTkButton(
            file_row,
            text="✕",
            width=30,
            height=28,
            fg_color="transparent",
            hover_color=COLORS["border"],
            text_color=COLORS["text_secondary"],
            command=self._clear_file,
        )
        self._clear_file_btn.pack(side="right", padx=6)

        # Scan Scope Checkboxes
        self._chk_screen_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            card,
            text="Chụp ảnh màn hình / cửa sổ đang mở (Bỏ chọn nếu lỗi không hiện trên màn hình để chạy nhanh hơn)",
            variable=self._chk_screen_var,
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_primary"],
        ).pack(fill="x", padx=20, pady=(0, 6))

        self._chk_deep_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            card,
            text="Quét sâu hệ thống song song (~2–3s: Event Viewer 24h, Driver lỗi, Proxy/Mạng, Office, Ổ đĩa, Máy in)",
            variable=self._chk_deep_var,
            font=(FONT_FAMILY, 12),
            text_color=COLORS["text_primary"],
        ).pack(fill="x", padx=20, pady=(0, 16))

        # Action Buttons
        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(0, 16))

        ctk.CTkButton(
            btn_row,
            text="Hủy bỏ",
            width=120,
            height=40,
            font=(FONT_FAMILY, 13),
            fg_color=("gray78", "#334155"),
            hover_color=("gray68", "#475569"),
            text_color=COLORS["text_primary"],
            command=self.destroy,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="🚀 Bắt đầu AI Chẩn đoán & Sửa lỗi",
            width=270,
            height=40,
            font=(FONT_FAMILY, 13, "bold"),
            fg_color=COLORS["purple"],
            hover_color=COLORS["purple_hover"],
            text_color="#FFFFFF",
            command=self._handle_submit,
        ).pack(side="right")

        self.lift()
        self.focus_force()
        self._prompt_box.focus_set()

    def _insert_chip(self, text: str) -> None:
        current = self._prompt_box.get("1.0", "end").strip()
        if current:
            self._prompt_box.insert("end", "\n" + text)
        else:
            self._prompt_box.insert("1.0", text)

    def _pick_file(self) -> None:
        self.attributes("-topmost", False)
        path = filedialog.askopenfilename(
            parent=self,
            title="Chọn tệp bị lỗi (Excel, Word, PowerPoint, Log...)",
            filetypes=[
                ("Tệp Office & Nhật ký", "*.xlsx *.xlsm *.xls *.docx *.docm *.doc *.pptx *.log *.txt *.csv *.xml *.json"),
                ("Tất cả tệp tin", "*.*"),
            ],
        )
        self.attributes("-topmost", True)
        if path:
            self._attached_file = path
            self._file_lbl.configure(text=Path(path).name, text_color=COLORS["accent"])

    def _clear_file(self) -> None:
        self._attached_file = None
        self._file_lbl.configure(text="Chưa đính kèm tệp (tùy chọn)", text_color=COLORS["text_secondary"])

    def _handle_submit(self) -> None:
        prompt = self._prompt_box.get("1.0", "end").strip()
        inc_screen = self._chk_screen_var.get()
        inc_deep = self._chk_deep_var.get()
        attached = self._attached_file
        self.destroy()
        self._on_submit(prompt, inc_screen, inc_deep, attached)


# ---------------------------------------------------------------------------
# 2. Live Progress Dialog
# ---------------------------------------------------------------------------

class ProgressDialog(ctk.CTkToplevel):
    """Non-blocking progress modal updated safely from background worker threads."""

    def __init__(self, master: Any, title: str, initial_message: str = "Đang chuẩn bị...") -> None:
        super().__init__(master)
        self.title(f"WinAutoFix AI — {title}")
        self.configure(fg_color=COLORS["bg_app"])
        self.resizable(False, False)
        self.attributes("-topmost", True)
        _apply_window_icon(self)
        _center_window(self, 540, 210)

        self.protocol("WM_DELETE_WINDOW", lambda: None)

        container = ctk.CTkFrame(self, fg_color=COLORS["bg_card"], corner_radius=14)
        container.pack(fill="both", expand=True, padx=16, pady=16)

        self._title_lbl = ctk.CTkLabel(
            container,
            text=title,
            font=(FONT_FAMILY, 16, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        self._title_lbl.pack(fill="x", padx=20, pady=(18, 6))

        self._status_lbl = ctk.CTkLabel(
            container,
            text=initial_message,
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=470,
            justify="left",
        )
        self._status_lbl.pack(fill="x", padx=20, pady=(0, 14))

        self._progress = ctk.CTkProgressBar(
            container,
            height=12,
            corner_radius=6,
            progress_color=COLORS["accent"],
        )
        self._progress.pack(fill="x", padx=20, pady=(0, 8))
        self._progress.set(0.05)

        self._pct_lbl = ctk.CTkLabel(
            container,
            text="5%",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["accent"],
            anchor="e",
        )
        self._pct_lbl.pack(fill="x", padx=20, pady=(0, 12))

    def update_progress(self, percent: int, message: str) -> None:
        """Thread-safe progress bar & status update."""
        clamped = max(0, min(100, int(percent)))

        def _apply() -> None:
            if not self.winfo_exists():
                return
            self._progress.set(clamped / 100.0)
            self._pct_lbl.configure(text=f"{clamped}%")
            self._status_lbl.configure(text=message)

        try:
            self.after(0, _apply)
        except Exception:
            pass

    def close_safe(self) -> None:
        """Thread-safe destroy."""
        try:
            self.after(0, lambda: self.destroy() if self.winfo_exists() else None)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 3. Two-Step Safety Confirmation Dialog
# ---------------------------------------------------------------------------

class TwoStepConfirmDialog(ctk.CTkToplevel):
    """Strict 2-step confirmation dialog before running commands outside SAFE_AUTO."""

    def __init__(
        self,
        master: Any,
        command: str,
        reason: str,
        result_holder: dict[str, bool],
        done_event: threading.Event,
    ) -> None:
        super().__init__(master)
        self._result_holder = result_holder
        self._done_event = done_event
        self._result_holder["approved"] = False

        self.title("WinAutoFix AI — Xác nhận an toàn 2 bước")
        self.configure(fg_color=COLORS["bg_app"])
        self.resizable(False, False)
        self.attributes("-topmost", True)
        _apply_window_icon(self)
        _center_window(self, 600, 390)
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        card = ctk.CTkFrame(self, fg_color=COLORS["bg_card"], corner_radius=14)
        card.pack(fill="both", expand=True, padx=16, pady=16)

        header = ctk.CTkLabel(
            card,
            text="⚠️ Yêu cầu xác nhận an toàn 2 bước",
            font=(FONT_FAMILY, 17, "bold"),
            text_color=COLORS["warning"],
            anchor="w",
        )
        header.pack(fill="x", padx=20, pady=(18, 6))

        reason_lbl = ctk.CTkLabel(
            card,
            text=f"Lý do cần xác nhận: {reason}",
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_primary"],
            anchor="w",
            wraplength=520,
            justify="left",
        )
        reason_lbl.pack(fill="x", padx=20, pady=(0, 10))

        cmd_title = ctk.CTkLabel(
            card,
            text="Lệnh dự kiến thực thi:",
            font=(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        cmd_title.pack(fill="x", padx=20)

        cmd_box = ctk.CTkTextbox(
            card,
            height=90,
            font=(MONO_FONT, 12),
            fg_color=COLORS["bg_card_alt"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=8,
        )
        cmd_box.pack(fill="x", padx=20, pady=(4, 14))
        cmd_box.insert("1.0", command)
        cmd_box.configure(state="disabled")

        self._step1_var = ctk.BooleanVar(value=False)
        self._step1_check = ctk.CTkCheckBox(
            card,
            text="Bước 1: Tôi đã đọc kỹ lệnh trên, hiểu rõ tác động và muốn tiếp tục.",
            variable=self._step1_var,
            command=self._on_toggle_step1,
            font=(FONT_FAMILY, 13),
            text_color=COLORS["text_primary"],
        )
        self._step1_check.pack(fill="x", padx=20, pady=(0, 18))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(0, 16))

        cancel_btn = ctk.CTkButton(
            btn_row,
            text="Hủy bỏ (An toàn)",
            command=self._on_cancel,
            fg_color=("gray75", "#334155"),
            hover_color=("gray65", "#475569"),
            text_color=COLORS["text_primary"],
            font=(FONT_FAMILY, 13, "bold"),
            height=38,
            width=160,
        )
        cancel_btn.pack(side="left")

        self._confirm_btn = ctk.CTkButton(
            btn_row,
            text="Bước 2: Xác nhận thực thi",
            command=self._on_confirm,
            state="disabled",
            fg_color=COLORS["warning"],
            hover_color="#B45309",
            text_color="#FFFFFF",
            font=(FONT_FAMILY, 13, "bold"),
            height=38,
            width=210,
        )
        self._confirm_btn.pack(side="right")

        self.lift()
        self.focus_force()

    def _on_toggle_step1(self) -> None:
        self._confirm_btn.configure(state="normal" if self._step1_var.get() else "disabled")

    def _on_confirm(self) -> None:
        if not self._step1_var.get():
            return
        self._result_holder["approved"] = True
        self._done_event.set()
        self.destroy()

    def _on_cancel(self) -> None:
        self._result_holder["approved"] = False
        self._done_event.set()
        self.destroy()


# ---------------------------------------------------------------------------
# 4. Rich Diagnosis & Remediation Result Popup
# ---------------------------------------------------------------------------

class DiagnosisPopup(ctk.CTkToplevel):
    """Beginner-friendly Vietnamese report popup for AI Vision, Printer Doctor, or Quick Fix."""

    def __init__(
        self,
        master: Any,
        title: str,
        category: str,
        root_cause: str,
        actions: list[str] | None = None,
        manual_steps: list[str] | None = None,
        warnings: list[str] | None = None,
        screenshot_image: Any = None,
    ) -> None:
        super().__init__(master)
        self.title(f"WinAutoFix AI — {title}")
        self.configure(fg_color=COLORS["bg_app"])
        self.minsize(600, 460)
        self.attributes("-topmost", True)
        _apply_window_icon(self)
        _center_window(self, 700, 580)

        header_card = ctk.CTkFrame(self, fg_color=COLORS["bg_card"], corner_radius=12)
        header_card.pack(fill="x", padx=16, pady=(16, 10))

        badge_text, badge_fg, _ = CATEGORY_BADGES.get(
            category.lower(), ("CHẨN ĐOÁN HỆ THỐNG", "#0284C7", "#E0F2FE")
        )
        badge = ctk.CTkLabel(
            header_card,
            text=f"  {badge_text}  ",
            font=(FONT_FAMILY, 11, "bold"),
            fg_color=badge_fg,
            text_color="#FFFFFF",
            corner_radius=6,
            height=24,
        )
        badge.pack(anchor="w", padx=16, pady=(14, 6))

        title_lbl = ctk.CTkLabel(
            header_card,
            text=title,
            font=(FONT_FAMILY, 17, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
            wraplength=640,
            justify="left",
        )
        title_lbl.pack(fill="x", padx=16, pady=(0, 14))

        scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["bg_card"], corner_radius=12)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        if screenshot_image is not None:
            try:
                from PIL import Image

                thumb = screenshot_image.copy()
                thumb.thumbnail((560, 200), Image.Resampling.LANCZOS)
                ctk_img = ctk.CTkImage(light_image=thumb, dark_image=thumb, size=(thumb.width, thumb.height))
                img_lbl = ctk.CTkLabel(scroll, image=ctk_img, text="")
                img_lbl.image = ctk_img
                img_lbl.pack(pady=(8, 12))
            except Exception:
                pass

        self._add_section(scroll, "🔍 Nguyên nhân / Phân tích", [root_cause], COLORS["text_primary"])

        if warnings:
            self._add_section(scroll, "⚠️ Cảnh báo cần lưu ý", warnings, COLORS["warning"])

        if actions:
            self._add_section(scroll, "✅ Hành động đã tự động thực hiện", actions, COLORS["success"])

        if manual_steps:
            step_box = ctk.CTkFrame(
                scroll,
                fg_color=COLORS["bg_card_alt"],
                border_width=1,
                border_color=COLORS["accent"],
                corner_radius=10,
            )
            step_box.pack(fill="x", padx=8, pady=(8, 10))
            ctk.CTkLabel(
                step_box,
                text="🛠️ Hướng dẫn thao tác từng bước dành cho bạn",
                font=(FONT_FAMILY, 14, "bold"),
                text_color=COLORS["accent"],
                anchor="w",
            ).pack(fill="x", padx=14, pady=(12, 6))
            for step in manual_steps:
                ctk.CTkLabel(
                    step_box,
                    text=step,
                    font=(FONT_FAMILY, 13),
                    text_color=COLORS["text_primary"],
                    anchor="w",
                    wraplength=600,
                    justify="left",
                ).pack(fill="x", padx=14, pady=(0, 6))
            ctk.CTkLabel(step_box, text="", height=4).pack()

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(0, 14))

        close_btn = ctk.CTkButton(
            footer,
            text="Đã hiểu & Đóng",
            command=self.destroy,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            font=(FONT_FAMILY, 13, "bold"),
            height=38,
            width=160,
        )
        close_btn.pack(side="right")

        self.lift()
        self.focus_force()
        self.after(800, lambda: self.attributes("-topmost", False) if self.winfo_exists() else None)

    @staticmethod
    def _add_section(parent: Any, heading: str, items: list[str], title_color: Any) -> None:
        ctk.CTkLabel(
            parent,
            text=heading,
            font=(FONT_FAMILY, 14, "bold"),
            text_color=title_color,
            anchor="w",
        ).pack(fill="x", padx=10, pady=(10, 4))

        for item in items:
            ctk.CTkLabel(
                parent,
                text=item,
                font=(FONT_FAMILY, 13),
                text_color=COLORS["text_primary"],
                anchor="w",
                wraplength=610,
                justify="left",
            ).pack(fill="x", padx=16, pady=(0, 5))
