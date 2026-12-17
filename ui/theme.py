"""Modern minimalist design tokens (colors & Vietnamese-ready typography) for CustomTkinter."""

from __future__ import annotations

FONT_FAMILY = "Segoe UI"
MONO_FONT = "Consolas"

# (Light mode, Dark mode) tuples for crisp CustomTkinter theming
COLORS = {
    "bg_app": ("#F1F5F9", "#0B1120"),
    "bg_sidebar": ("#FFFFFF", "#0F172A"),
    "bg_card": ("#FFFFFF", "#1E293B"),
    "bg_card_alt": ("#F8FAFC", "#162033"),
    "border": ("#E2E8F0", "#334155"),
    "text_primary": ("#0F172A", "#F8FAFC"),
    "text_secondary": ("#475569", "#94A3B8"),
    "accent": ("#0284C7", "#38BDF8"),
    "accent_hover": ("#0369A1", "#0EA5E9"),
    "success": ("#16A34A", "#22C55E"),
    "success_bg": ("#DCFCE7", "#14532D"),
    "warning": ("#D97706", "#F59E0B"),
    "warning_bg": ("#FEF3C7", "#451A03"),
    "danger": ("#DC2626", "#EF4444"),
    "danger_bg": ("#FEE2E2", "#450A0A"),
    "purple": ("#7C3AED", "#A78BFA"),
    "purple_hover": ("#6D28D9", "#8B5CF6"),
    "teal": ("#0D9488", "#14B8A6"),
    "teal_hover": ("#0F766E", "#0D9488"),
}

CATEGORY_BADGES = {
    "hardware": ("PHẦN CỨNG", "#DC2626", "#FEE2E2"),
    "printer": ("MÁY IN", "#D97706", "#FEF3C7"),
    "network": ("MẠNG / DNS / PROXY", "#0284C7", "#E0F2FE"),
    "office": ("OFFICE / EXCEL / WORD", "#0D9488", "#CCFBF1"),
    "driver": ("DRIVER / THIẾT BỊ", "#EA580C", "#FFEDD5"),
    "storage": ("Ổ ĐĨA / LƯU TRỮ", "#B45309", "#FEF3C7"),
    "security": ("BẢO MẬT / HỆ THỐNG", "#BE123C", "#FFE4E6"),
    "app_crash": ("ỨNG DỤNG CRASH", "#9333EA", "#F3E8FF"),
    "software": ("PHẦN MỀM / WINDOWS", "#7C3AED", "#EDE9FE"),
}
