"""Adw.Application cho cửa sổ quản lý chính."""
from __future__ import annotations

import sys

from gi.repository import Adw, Gio, Gtk

from .. import APP_ID, APP_NAME, VERSION
from ..config import MetaStore, Settings
from ..profiles import ProfileManager
from .common import install_css, sanitize_process_env
from .dialogs import PreferencesDialog
from .window import MainWindow

SHORTCUTS = [
    ("Chung", [("<Control>n", "Profile mới"), ("<Control>f", "Tìm profile"), ("F5", "Làm mới"),
               ("<Control>comma", "Cài đặt"), ("<Control>q", "Thoát")]),
    ("Sessions", [("<Control>e", "Mở trang Sessions"), ("<Control><Shift>s", "Đồng bộ tất cả session")]),
    ("Profile đang chọn", [("<Control>Return", "Mở Claude Desktop"), ("<Control>t", "Mở Claude Code CLI"),
                           ("<Control>d", "Nhân bản"), ("F2", "Đổi tên"), ("<Control>Delete", "Xóa")]),
    ("Terminal", [("<Control><Shift>c", "Sao chép"), ("<Control><Shift>v", "Dán")]),
]


class App(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.win: MainWindow | None = None
        self.pm: ProfileManager | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        install_css()
        self.pm = ProfileManager(Settings.load(), MetaStore())
        for name, cb in (("preferences", self._prefs), ("about", self._about), ("quit", lambda: self.quit()),
                         ("shortcuts", self._shortcuts)):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_a, cb=cb: cb())
            self.add_action(a)
        accels = {
            "app.quit": ["<Control>q"], "app.preferences": ["<Control>comma"], "win.new": ["<Control>n"],
            "win.search": ["<Control>f"], "win.refresh": ["F5"], "win.launch": ["<Control>Return"],
            "win.cli": ["<Control>t"], "win.duplicate": ["<Control>d"], "win.rename": ["F2"],
            "win.remove": ["<Control>Delete"], "app.shortcuts": ["<Control>question"],
            "win.sessions": ["<Control>e"], "win.sync": ["<Control><Shift>s"],
        }
        for action, keys in accels.items():
            self.set_accels_for_action(action, keys)

    def do_activate(self) -> None:
        if not self.win:
            self.win = MainWindow(self, self.pm)
        self.win.present()

    def _prefs(self) -> None:
        if self.win:
            PreferencesDialog(self.win).present(self.win)

    def _shortcuts(self) -> None:
        if not self.win:
            return
        if not hasattr(Adw, "ShortcutsDialog"):  # libadwaita < 1.8
            from .common import toast
            toast(self.win, "Cần libadwaita ≥ 1.8 để xem bảng phím tắt")
            return
        d = Adw.ShortcutsDialog()
        for title, items in SHORTCUTS:
            sec = Adw.ShortcutsSection(title=title)
            for accel, label in items:
                sec.add(Adw.ShortcutsItem(title=label, accelerator=accel))
            d.add(sec)
        d.present(self.win)

    def _about(self) -> None:
        d = Adw.AboutDialog(
            application_name=APP_NAME, version=VERSION, application_icon=APP_ID,
            developer_name="beheoxinh",
            comments="Tạo, clone và quản lý nhiều profile Claude Desktop, định tuyến đăng nhập claude:// "
                     "và cấu hình/đăng nhập Claude Code CLI riêng cho từng profile.",
            license_type=Gtk.License.MIT_X11,
        )
        d.present(self.win)


def run_app(argv: list[str]) -> int:
    sanitize_process_env()
    return App().run([sys.argv[0], *argv])
