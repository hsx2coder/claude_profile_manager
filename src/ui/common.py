"""Tiện ích dùng chung cho UI: chạy nền, tải icon, hộp thoại xác nhận."""
from __future__ import annotations

import os
import threading
import traceback
from typing import Any, Callable

from gi.repository import Adw, Gdk, GLib, Gtk

from ..util import clean_env


def sanitize_process_env() -> None:
    """Loại biến môi trường của phiên Claude đang chạy app khỏi chính tiến trình app."""
    cleaned = clean_env()
    for k in list(os.environ):
        if k not in cleaned:
            del os.environ[k]


def run_async(fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
              on_error: Callable[[Exception], None] | None = None) -> None:
    def worker() -> None:
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001 — báo lỗi lên UI
            traceback.print_exc()
            if on_error:
                err = e  # `e` bị xóa khi rời khối except → giữ tham chiếu riêng
                GLib.idle_add(lambda err=err: (on_error(err), False)[1])
            return
        if on_done:
            GLib.idle_add(lambda: (on_done(result), False)[1])

    threading.Thread(target=worker, daemon=True).start()


def defer(fn: Callable[..., Any], *args: Any) -> None:
    """Chạy fn ở vòng lặp sự kiện kế tiếp.

    Dùng cho mọi handler notify::selected / notify::active mà có thể dựng lại UI: thay đổi model hay
    hủy widget ngay trong lúc GTK đang phát tín hiệu của chính widget đó gây use-after-free."""
    def run() -> bool:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 — không để lỗi làm chết vòng lặp GTK
            traceback.print_exc()
        return False

    GLib.idle_add(run)


def tilde(path: str) -> str:
    """Rút gọn đường dẫn trong thư mục nhà thành ~/… để hiển thị."""
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def load_texture(path: str) -> Gdk.Texture | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        return Gdk.Texture.new_from_filename(path)
    except GLib.Error:
        return None


def profile_image(path: str, size: int, fallback: str = "avatar-default-symbolic") -> Gtk.Image:
    img = Gtk.Image(pixel_size=size)
    set_image(img, path, fallback)
    return img


def set_image(img: Gtk.Image, path: str, fallback: str = "avatar-default-symbolic") -> None:
    tex = load_texture(path)
    if tex:
        img.set_from_paintable(tex)
    else:
        img.set_from_icon_name(fallback)


def toast(widget: Gtk.Widget, text: str, timeout: int = 3) -> None:
    win = widget.get_root()
    overlay = getattr(win, "toast_overlay", None)
    if overlay:
        t = Adw.Toast.new(text)
        t.set_timeout(timeout)
        overlay.add_toast(t)


def error_dialog(parent: Gtk.Widget, heading: str, err: Exception | str) -> None:
    d = Adw.AlertDialog(heading=heading, body=str(err))
    d.add_response("ok", "Đóng")
    d.present(parent)


def confirm(parent: Gtk.Widget, heading: str, body: str, ok_label: str, on_ok: Callable[[], None],
            destructive: bool = False, extra: Gtk.Widget | None = None) -> Adw.AlertDialog:
    d = Adw.AlertDialog(heading=heading, body=body)
    d.set_body_use_markup(False)
    d.add_response("cancel", "Hủy")
    d.add_response("ok", ok_label)
    d.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                              else Adw.ResponseAppearance.SUGGESTED)
    d.set_default_response("cancel" if destructive else "ok")
    d.set_close_response("cancel")
    if extra:
        d.set_extra_child(extra)
    d.connect("response", lambda _d, r: on_ok() if r == "ok" else None)
    d.present(parent)
    return d


def icon_button(icon: str, tooltip: str, cb: Callable[..., None], *, flat: bool = True) -> Gtk.Button:
    b = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    if flat:
        b.add_css_class("flat")
    b.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    b.connect("clicked", lambda *_: cb())
    return b


def text_button(label: str, cb: Callable[..., None], *, css: str = "", icon: str = "") -> Gtk.Button:
    if icon:
        content = Adw.ButtonContent(label=label, icon_name=icon)
        b = Gtk.Button(child=content, valign=Gtk.Align.CENTER)
    else:
        b = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    if css:
        for c in css.split():
            b.add_css_class(c)
    b.connect("clicked", lambda *_: cb())
    return b


def copy_to_clipboard(widget: Gtk.Widget, text: str) -> None:
    widget.get_clipboard().set(text)
    toast(widget, "Đã sao chép vào clipboard")


def rgba_from_hex(value: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.parse(value or "#8b5cf6")
    return c


def hex_from_rgba(c: Gdk.RGBA) -> str:
    return "#{:02x}{:02x}{:02x}".format(round(c.red * 255), round(c.green * 255), round(c.blue * 255))


def string_combo(title: str, items: list[str], subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, model=Gtk.StringList.new(items))
    if subtitle:
        row.set_subtitle(subtitle)
    return row


CSS = """
.profile-hero-name { font-size: 1.6em; font-weight: 800; }
.running-dot { color: @success_color; }
.dim-dot { color: alpha(currentColor, 0.25); }
.route-star { color: @accent_color; }
.status-ok { color: @success_color; }
.status-warn { color: @warning_color; }
.status-err { color: @error_color; }
.vte-frame { border-radius: 12px; }
.mono { font-family: monospace; }
.sidebar-subtitle { font-size: 0.85em; }
.badge-pill { padding: 2px 8px; border-radius: 999px; font-size: 0.8em; font-weight: 700;
              background: alpha(@accent_bg_color, 0.18); color: @accent_color; }
.badge-pill.success { background: alpha(@success_bg_color, 0.18); color: @success_color; }
.badge-pill.warning { background: alpha(@warning_bg_color, 0.22); color: @warning_color; }
row.drop-candidate { box-shadow: inset 0 0 0 1px alpha(@accent_color, 0.55); border-radius: 8px; }
row:drop(active) { background: alpha(@accent_bg_color, 0.28); box-shadow: inset 0 0 0 2px @accent_color;
                   border-radius: 8px; }
"""


def install_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    display = Gdk.Display.get_default()
    if display:
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def pill(text: str, kind: str = "") -> Gtk.Label:
    lbl = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
    lbl.add_css_class("badge-pill")
    if kind:
        lbl.add_css_class(kind)
    return lbl
