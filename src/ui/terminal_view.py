"""Terminal nhúng (VTE) để chạy `claude auth login`, `claude` ... ngay trong app."""
from __future__ import annotations

import os
from typing import Callable

from gi.repository import Adw, Gdk, GLib, Gtk

try:
    import gi

    gi.require_version("Vte", "3.91")
    from gi.repository import Vte

    HAVE_VTE = True
except (ImportError, ValueError):
    Vte = None
    HAVE_VTE = False


class TerminalView(Gtk.Box):
    """Khung terminal + thanh trạng thái. Gọi run(argv) để chạy lệnh."""

    def __init__(self, on_exit: Callable[[int], None] | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.on_exit = on_exit
        self.running = False
        self.pid = -1
        self.term = Vte.Terminal()
        self.term.set_vexpand(True)
        self.term.set_hexpand(True)
        self.term.set_scrollback_lines(5000)
        self.term.set_mouse_autohide(True)
        self.term.set_size(100, 28)
        self.term.connect("child-exited", self._on_child_exited)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.term.add_controller(keys)
        self._apply_colors()
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self._apply_colors())

        frame = Gtk.Frame(child=self.term)
        frame.add_css_class("vte-frame")
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        self.append(frame)

        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.add_css_class("dim-label")
        self.status.add_css_class("caption")
        self.append(self.status)

    def _apply_colors(self) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        fg, bg = Gdk.RGBA(), Gdk.RGBA()
        fg.parse("#e8e8e8" if dark else "#1f1f1f")
        bg.parse("#1e1e1e" if dark else "#fafafa")
        self.term.set_colors(fg, bg, None)

    def _on_key(self, _ctl, keyval, _code, state) -> bool:
        mods = state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        if mods == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
            if keyval in (Gdk.KEY_C, Gdk.KEY_c):
                self.copy()
                return True
            if keyval in (Gdk.KEY_V, Gdk.KEY_v):
                self.paste()
                return True
        return False

    def copy(self) -> None:
        self.term.copy_clipboard_format(Vte.Format.TEXT)

    def paste(self) -> None:
        self.term.paste_clipboard()
        self.term.grab_focus()

    def run(self, argv: list[str], cwd: str = "") -> None:
        cwd = cwd if cwd and os.path.isdir(cwd) else os.path.expanduser("~")
        self.status.set_text("Đang chạy: " + " ".join(argv[-4:]))
        self.running = True
        # PyGObject (VTE 0.84): child_setup, child_setup_data, timeout, cancellable, callback
        self.term.spawn_async(Vte.PtyFlags.DEFAULT, cwd, argv, None, GLib.SpawnFlags.SEARCH_PATH,
                              None, None, -1, None, self._on_spawned)
        self.term.grab_focus()

    def _on_spawned(self, _term, pid, error, *_args) -> None:
        if error is not None or pid == -1:
            self.running = False
            msg = error.message if error is not None else "không rõ"
            self.status.set_text(f"Không chạy được lệnh: {msg}")
            if self.on_exit:
                self.on_exit(-1)
            return
        self.pid = pid

    def _on_child_exited(self, _term, status: int) -> None:
        self.running = False
        try:
            code = os.waitstatus_to_exitcode(status)  # VTE trả về wait status thô
        except ValueError:
            code = status
        self.status.set_text("✔ Hoàn tất" if code == 0 else f"Kết thúc với mã {code}")
        if self.on_exit:
            self.on_exit(code)

    def kill(self) -> None:
        if self.running and self.pid > 0:
            try:
                os.kill(self.pid, 15)
            except OSError:
                pass


class TerminalDialog(Adw.Dialog):
    """Hộp thoại terminal: dùng cho đăng nhập/đăng xuất CLI."""

    def __init__(self, title: str, argv: list[str], *, subtitle: str = "", cwd: str = "",
                 on_finished: Callable[[int], None] | None = None) -> None:
        super().__init__(title=title, content_width=860, content_height=560)
        self._on_finished = on_finished
        self._code: int | None = None
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.pack_start(self._btn("edit-copy-symbolic", "Sao chép (Ctrl+Shift+C)", lambda: self.view.copy()))
        header.pack_start(self._btn("edit-paste-symbolic", "Dán (Ctrl+Shift+V)", lambda: self.view.paste()))
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6, margin_bottom=12,
                      margin_start=12, margin_end=12)
        if subtitle:
            hint = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            hint.add_css_class("dim-label")
            box.append(hint)
        self.view = TerminalView(on_exit=self._exited)
        box.append(self.view)
        tv.set_content(box)
        self.set_child(tv)
        self.connect("closed", self._on_closed)
        self.view.run(argv, cwd)

    @staticmethod
    def _btn(icon: str, tip: str, cb) -> Gtk.Button:
        b = Gtk.Button(icon_name=icon, tooltip_text=tip)
        b.connect("clicked", lambda *_: cb())
        return b

    def _exited(self, code: int) -> None:
        self._code = code

    def _on_closed(self, *_a) -> None:
        if self.view.running:
            self.view.kill()
        if self._on_finished:
            self._on_finished(self._code if self._code is not None else -1)


class TerminalWindow(Adw.Window):
    """Cửa sổ riêng (không modal) cho phiên Claude Code dài."""

    def __init__(self, app: Gtk.Application, title: str, argv: list[str], cwd: str = "") -> None:
        super().__init__(application=app, title=title, default_width=1000, default_height=680)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=title, subtitle=cwd or os.path.expanduser("~")))
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=8,
                      margin_start=8, margin_end=8)
        self.view = TerminalView(on_exit=lambda c: self.set_title(f"{title} — đã kết thúc ({c})"))
        box.append(self.view)
        header.pack_start(TerminalDialog._btn("edit-copy-symbolic", "Sao chép (Ctrl+Shift+C)", self.view.copy))
        header.pack_start(TerminalDialog._btn("edit-paste-symbolic", "Dán (Ctrl+Shift+V)", self.view.paste))
        tv.set_content(box)
        self.set_content(tv)
        self.connect("close-request", self._on_close)
        self.view.run(argv, cwd)

    def _on_close(self, *_a) -> bool:
        self.view.kill()
        return False
