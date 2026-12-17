"""Modern CustomTkinter popups: ProgressDialog, TwoStepConfirmDialog, and DiagnosisPopup."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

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
# 1. Live Progress Dialog (for 1-Click Auto-Fix, Printer Doctor, AI Scan, SFC)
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
        _center_window(self, 520, 210)

        # Prevent closing accidentally mid-execution (user can still hide if needed)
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
            wraplength=450,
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
# 2. Two-Step Safety Confirmation Dialog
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

        # Step 1: Mandatory checkbox acknowledgement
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

        # Step 2: Action buttons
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
# 3. Rich Diagnosis & Remediation Result Popup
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
        self.minsize(580, 440)
        self.attributes("-topmost", True)
        _apply_window_icon(self)
        _center_window(self, 680, 560)

        # Header section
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
            wraplength=620,
            justify="left",
        )
        title_lbl.pack(fill="x", padx=16, pady=(0, 14))

        # Scrollable content body
        scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["bg_card"], corner_radius=12)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # Optional screenshot preview
        if screenshot_image is not None:
            try:
                from PIL import Image

                thumb = screenshot_image.copy()
                thumb.thumbnail((560, 200), Image.Resampling.LANCZOS)
                ctk_img = ctk.CTkImage(light_image=thumb, dark_image=thumb, size=(thumb.width, thumb.height))
                img_lbl = ctk.CTkLabel(scroll, image=ctk_img, text="")
                img_lbl.image = ctk_img  # keep reference
                img_lbl.pack(pady=(8, 12))
            except Exception:
                pass

        # Root cause
        self._add_section(scroll, "🔍 Nguyên nhân / Phân tích", [root_cause], COLORS["text_primary"])

        # Warnings (if any)
        if warnings:
            self._add_section(scroll, "⚠️ Cảnh báo cần lưu ý", warnings, COLORS["warning"])

        # Actions executed
        if actions:
            self._add_section(scroll, "✅ Hành động đã tự động thực hiện", actions, COLORS["success"])

        # Manual physical steps (highlighted clearly for non-technical users)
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
                    wraplength=580,
                    justify="left",
                ).pack(fill="x", padx=14, pady=(0, 6))
            ctk.CTkLabel(step_box, text="", height=4).pack()

        # Footer close button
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
        # Allow user to interact normally after raising above error window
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
                wraplength=590,
                justify="left",
            ).pack(fill="x", padx=16, pady=(0, 5))
