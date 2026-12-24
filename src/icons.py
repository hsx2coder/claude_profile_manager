"""Sinh icon profile: icon gốc Claude + huy hiệu tròn có chữ cái (port từ claude-add-profile.sh)."""
from __future__ import annotations

import glob
import hashlib
import os

PALETTE: list[tuple[int, int, int]] = [
    (139, 92, 246),   # purple
    (245, 158, 11),   # amber
    (236, 72, 153),   # pink
    (6, 182, 212),    # cyan
    (239, 68, 68),    # red
    (99, 102, 241),   # indigo
    (132, 204, 22),   # lime
    (20, 184, 166),   # teal
    (249, 115, 22),   # orange
    (217, 70, 239),   # fuchsia
]

# Huy hiệu: tâm (200, 200), bán kính trong 48. Lấy mẫu sát mép trong (ngoài vùng chữ) ở 4 phía và
# chọn màu xuất hiện nhiều nhất — điểm cũ (175, 200) trúng nét chữ rộng như "W" hoặc 2 chữ cái.
BADGE_SAMPLE_POINTS = ((200, 157), (157, 200), (243, 200), (200, 243), (175, 200))


def _badge_rgb(im) -> tuple[int, int, int] | None:
    counts: dict[tuple[int, int, int], int] = {}
    for pt in BADGE_SAMPLE_POINTS:
        r, g, b, a = im.getpixel(pt)
        if a > 200:
            counts[(r, g, b)] = counts.get((r, g, b), 0) + 1
    if not counts:
        return None
    rgb, n = max(counts.items(), key=lambda kv: kv[1])
    return rgb if n >= 2 else None


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.strip().lstrip("#")
    if len(v) != 6:
        raise ValueError(f"Màu không hợp lệ: {value!r}")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _dist(c1, c2) -> int:
    return sum((a - b) ** 2 for a, b in zip(c1, c2))


def used_badge_colors(icon_dir: str, exclude: str | None = None) -> list[tuple[int, int, int]]:
    from PIL import Image

    used = []
    for p in glob.glob(os.path.join(icon_dir, "claude-*.png")):
        if exclude and os.path.abspath(p) == os.path.abspath(exclude):
            continue
        try:
            with Image.open(p) as im:
                im = im.convert("RGBA")
                if im.size == (256, 256):
                    rgb = _badge_rgb(im)
                    if rgb:
                        used.append(rgb)
        except Exception:
            continue
    return used


def read_badge_color(icon_path: str) -> str | None:
    from PIL import Image

    try:
        with Image.open(icon_path) as im:
            im = im.convert("RGBA")
            if im.size != (256, 256):
                return None
            rgb = _badge_rgb(im)
            return rgb_to_hex(rgb) if rgb else None
    except Exception:
        return None


def pick_color(profile: str, icon_dir: str, icon_path: str) -> tuple[int, int, int]:
    used = used_badge_colors(icon_dir, exclude=icon_path)
    for cand in PALETTE:
        if all(_dist(cand, u) > 2500 for u in used):
            return cand
    idx = int(hashlib.sha256(profile.encode("utf-8")).hexdigest(), 16) % len(PALETTE)
    return PALETTE[idx]


def render_icon(
    profile: str,
    icon_path: str,
    *,
    base_icon: str,
    icon_dir: str,
    font_path: str = "",
    color: str = "",
    letter: str = "",
) -> str:
    """Ghi icon PNG 256x256 vào icon_path. Trả về màu huy hiệu dạng #rrggbb."""
    from PIL import Image, ImageDraw, ImageFont

    if not base_icon or not os.path.isfile(base_icon):
        raise FileNotFoundError("Không tìm thấy icon gốc của claude-desktop (xem Cài đặt → Icon gốc)")

    with Image.open(base_icon) as im:
        base = im.convert("RGBA")
    if base.size != (256, 256):
        base = base.resize((256, 256), Image.Resampling.LANCZOS)

    chosen = hex_to_rgb(color) if color else pick_color(profile, icon_dir, icon_path)

    scale = 4
    overlay = Image.new("RGBA", (256 * scale, 256 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.ellipse([148 * scale, 148 * scale, 252 * scale, 252 * scale], fill=(255, 255, 255, 255))
    draw.ellipse([152 * scale, 152 * scale, 248 * scale, 248 * scale], fill=(*chosen, 255))

    text = (letter or profile[:1]).strip()[:2].upper() or "?"
    size = 56 if len(text) == 1 else 40
    if font_path and os.path.isfile(font_path):
        font = ImageFont.truetype(font_path, size * scale)
    else:
        font = ImageFont.load_default(size=size * scale)
    draw.text((200 * scale, 202 * scale), text, fill=(255, 255, 255, 255), font=font, anchor="mm")

    badge = overlay.resize((256, 256), Image.Resampling.LANCZOS)
    out = Image.alpha_composite(base, badge)
    os.makedirs(os.path.dirname(icon_path), exist_ok=True)
    tmp = icon_path + ".tmp.png"
    out.save(tmp, "PNG")
    os.replace(tmp, icon_path)
    return rgb_to_hex(chosen)
