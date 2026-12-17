"""Generate crisp multi-resolution application icons for WinAutoFix AI."""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw


def draw_app_icon(size: int = 256, status_color: tuple[int, int, int] | None = None) -> Image.Image:
    """Render the WinAutoFix AI shield + lightning emblem at the requested pixel size.

    Rendered at 4x supersampling and downsampled with LANCZOS for sharp edges
    at small tray sizes (16x16 / 32x32) and crisp detail at 256x256.
    """
    scale = 4
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(canvas_size * 0.06)
    cx = canvas_size // 2
    top = pad
    bottom = canvas_size - pad
    left = pad + int(canvas_size * 0.06)
    right = canvas_size - pad - int(canvas_size * 0.06)
    mid_y = int(canvas_size * 0.56)

    # Shield polygon (smooth faceted crest)
    shield_outer = [
        (cx, top),
        (right, top + int(canvas_size * 0.14)),
        (right - int(canvas_size * 0.03), mid_y),
        (cx + int(canvas_size * 0.22), int(canvas_size * 0.80)),
        (cx, bottom),
        (cx - int(canvas_size * 0.22), int(canvas_size * 0.80)),
        (left + int(canvas_size * 0.03), mid_y),
        (left, top + int(canvas_size * 0.14)),
    ]

    # Deep sapphire/cyan base shield
    draw.polygon(shield_outer, fill=(15, 118, 210, 255))

    # Right half highlight facet for modern 3D feel
    shield_right = [
        (cx, top),
        (right, top + int(canvas_size * 0.14)),
        (right - int(canvas_size * 0.03), mid_y),
        (cx + int(canvas_size * 0.22), int(canvas_size * 0.80)),
        (cx, bottom),
    ]
    draw.polygon(shield_right, fill=(24, 154, 240, 255))

    # Crisp inner border
    inner_margin = int(canvas_size * 0.045)
    shield_inner = [
        (cx, top + inner_margin),
        (right - inner_margin, top + int(canvas_size * 0.14) + inner_margin // 2),
        (right - int(canvas_size * 0.03) - inner_margin, mid_y),
        (cx + int(canvas_size * 0.19), int(canvas_size * 0.78)),
        (cx, bottom - inner_margin),
        (cx - int(canvas_size * 0.19), int(canvas_size * 0.78)),
        (left + int(canvas_size * 0.03) + inner_margin, mid_y),
        (left + inner_margin, top + int(canvas_size * 0.14) + inner_margin // 2),
    ]
    draw.polygon(shield_inner, outline=(125, 211, 252, 180), width=max(2, scale * 2))

    # White/amber lightning bolt in the center (symbolizing 1-Click Auto-Fix)
    bolt = [
        (cx + int(canvas_size * 0.04), int(canvas_size * 0.20)),
        (cx - int(canvas_size * 0.17), int(canvas_size * 0.53)),
        (cx - int(canvas_size * 0.01), int(canvas_size * 0.53)),
        (cx - int(canvas_size * 0.07), int(canvas_size * 0.80)),
        (cx + int(canvas_size * 0.18), int(canvas_size * 0.44)),
        (cx + int(canvas_size * 0.02), int(canvas_size * 0.44)),
    ]
    draw.polygon(bolt, fill=(255, 255, 255, 255))

    # Optional tray status badge dot at bottom-right
    if status_color is not None:
        r = int(canvas_size * 0.16)
        bx = canvas_size - r - int(canvas_size * 0.04)
        by = canvas_size - r - int(canvas_size * 0.04)
        border = max(3, int(canvas_size * 0.035))
        draw.ellipse(
            (bx - r - border, by - r - border, bx + r + border, by + r + border),
            fill=(15, 23, 42, 255),
        )
        draw.ellipse((bx - r, by - r, bx + r, by + r), fill=(*status_color, 255))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_assets(output_dir: Path | None = None) -> tuple[Path, Path]:
    """Write app.png and multi-resolution app.ico into assets directory."""
    target_dir = output_dir or Path(__file__).resolve().parent
    target_dir.mkdir(parents=True, exist_ok=True)

    png_path = target_dir / "app.png"
    ico_path = target_dir / "app.ico"

    icon_256 = draw_app_icon(256)
    icon_256.save(png_path, format="PNG")

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon_256.save(ico_path, format="ICO", sizes=ico_sizes)
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = generate_assets()
    print(f"Generated: {ico} and {png}")
