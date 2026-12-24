"""Định tuyến liên kết đăng nhập claude:// qua ~/.config/mimeapps.list (thay claude-rearm-auth.sh)."""
from __future__ import annotations

import configparser
import io
import os

from .config import atomic_write_text

SCHEME = "x-scheme-handler/claude"
DEFAULT_SECTION = "Default Applications"
ADDED_SECTION = "Added Associations"


def _read(path: str) -> configparser.ConfigParser:
    c = configparser.ConfigParser(interpolation=None, strict=False)
    c.optionxform = str  # giữ nguyên hoa/thường
    if os.path.isfile(path):
        c.read(path, encoding="utf-8")
    return c


def _write(path: str, c: configparser.ConfigParser) -> None:
    buf = io.StringIO()
    c.write(buf, space_around_delimiters=False)
    atomic_write_text(path, buf.getvalue())


def _split(raw: str) -> list[str]:
    out: list[str] = []
    for x in raw.split(";"):
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def get_default(path: str) -> str:
    c = _read(path)
    if c.has_option(DEFAULT_SECTION, SCHEME):
        items = _split(c.get(DEFAULT_SECTION, SCHEME))
        return items[0] if items else ""
    return ""


def get_added(path: str) -> list[str]:
    c = _read(path)
    if c.has_option(ADDED_SECTION, SCHEME):
        return _split(c.get(ADDED_SECTION, SCHEME))
    return []


def set_default(path: str, chosen: str, also_known: list[str]) -> None:
    """Đặt handler mặc định cho claude:// và cập nhật Added Associations (chosen đứng đầu)."""
    c = _read(path)
    if not c.has_section(DEFAULT_SECTION):
        c.add_section(DEFAULT_SECTION)
    c.set(DEFAULT_SECTION, SCHEME, chosen)
    if not c.has_section(ADDED_SECTION):
        c.add_section(ADDED_SECTION)
    existing = _split(c.get(ADDED_SECTION, SCHEME)) if c.has_option(ADDED_SECTION, SCHEME) else []
    merged: list[str] = []
    for item in [chosen, *also_known, *existing]:
        if item and item not in merged:
            merged.append(item)
    c.set(ADDED_SECTION, SCHEME, ";".join(merged) + ";")
    _write(path, c)


def remove_desktop(path: str, desktop_name: str, fallback: str) -> str:
    """Gỡ desktop_name khỏi mimeapps. Nếu nó đang là mặc định thì đặt về fallback.

    Trả về fallback nếu đã đặt lại mặc định, ngược lại chuỗi rỗng.
    """
    if not os.path.isfile(path):
        return ""
    c = _read(path)
    changed = False
    reset_to = ""
    if c.has_option(DEFAULT_SECTION, SCHEME):
        if c.get(DEFAULT_SECTION, SCHEME).strip().rstrip(";") == desktop_name:
            c.set(DEFAULT_SECTION, SCHEME, fallback)
            reset_to = fallback
            changed = True
    if c.has_option(ADDED_SECTION, SCHEME):
        raw = c.get(ADDED_SECTION, SCHEME)
        items = [x for x in _split(raw) if x != desktop_name]
        if reset_to and reset_to not in items:
            items.insert(0, reset_to)
        if items:
            new_val = ";".join(items) + ";"
            if new_val != raw:
                c.set(ADDED_SECTION, SCHEME, new_val)
                changed = True
        else:
            c.remove_option(ADDED_SECTION, SCHEME)
            changed = True
    if changed:
        _write(path, c)
    return reset_to


def replace_desktop(path: str, old: str, new: str) -> None:
    """Đổi tên desktop file trong cả hai section (dùng khi đổi tên profile)."""
    if not os.path.isfile(path):
        return
    c = _read(path)
    changed = False
    for section in (DEFAULT_SECTION, ADDED_SECTION):
        if c.has_option(section, SCHEME):
            raw = c.get(section, SCHEME)
            items = [new if x == old else x for x in _split(raw)]
            dedup: list[str] = []
            for x in items:
                if x not in dedup:
                    dedup.append(x)
            new_val = ";".join(dedup) + (";" if section == ADDED_SECTION or raw.strip().endswith(";") else "")
            if new_val != raw:
                c.set(section, SCHEME, new_val)
                changed = True
    if changed:
        _write(path, c)
