"""Popup chọn profile nhận liên kết claude:// (thay claude-auth-dispatcher.sh dùng Zenity)."""
from __future__ import annotations

import sys
from urllib.parse import urlparse

from gi.repository import Adw, Gdk, Gio, Gtk

from .. import APP_ID
from ..config import MetaStore, Settings
from ..profiles import ProfileError, ProfileManager
from ..util import notify
from .common import install_css, profile_image, sanitize_process_env


class DispatcherWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, pm: ProfileManager, url: str) -> None:
        super().__init__(application=app, title="Chọn profile Claude", default_width=480, default_height=560,
                         resizable=True)
        self.pm = pm
        self.url = url
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Đăng nhập Claude", subtitle=self._short_url()))
        tv.add_top_bar(header)

        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(title="Gửi liên kết đăng nhập tới profile",
                                 description="Chọn phiên Claude sẽ nhận token đăng nhập.")
        running = pm.running()
        route = pm.route_target()
        first = None
        for p in pm.list():
            pids = running.get(p.name, [])
            row = Adw.ActionRow(title=p.display_name, activatable=True)
            row.set_subtitle(" · ".join(([p.name] if p.display_name != p.name else []) +
                                        (["đang chạy"] if pids else []) + ([p.meta.get("note")] if p.meta.get("note")
                                                                          else [])))
            row.add_prefix(profile_image(p.icon_path, 40))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, n=p.name: self.choose(n))
            g.add(row)
            if first is None or route == p.name:
                first = row
        row = Adw.ActionRow(title="Claude gốc (mặc định)", subtitle=pm.s.default_data_dir, activatable=True)
        row.add_prefix(profile_image(pm.s.resolved_base_icon, 40))
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        row.connect("activated", lambda *_: self.choose("default"))
        g.add(row)
        page.add(g)

        g2 = Adw.PreferencesGroup()
        self.remember = Adw.SwitchRow(title="Luôn dùng lựa chọn này",
                                      subtitle="Lần sau không hỏi nữa (đổi lại trong Claude Profile Manager)")
        g2.add(self.remember)
        page.add(g2)
        tv.set_content(page)
        self.set_content(tv)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, kv, *_: (self.close(), True)[1] if kv == Gdk.KEY_Escape else False)
        self.add_controller(keys)
        if first:
            first.grab_focus()

    def _short_url(self) -> str:
        try:
            u = urlparse(self.url)
            return f"{u.scheme}://{u.netloc}{u.path}"[:60] if u.scheme else "(không có liên kết)"
        except ValueError:
            return self.url[:60]

    def choose(self, name: str) -> None:
        try:
            if self.remember.get_active():
                self.pm.set_route(name)
            self.pm.launch(name, self.url)
            if self.pm.s.notifications:
                notify("Claude Auth", f"Đã gửi liên kết đăng nhập tới {name}")
        except (ProfileError, OSError) as e:
            d = Adw.AlertDialog(heading="Không mở được Claude", body=str(e))
            d.add_response("ok", "Đóng")
            d.present(self)
            return
        self.close()


class DispatcherApp(Adw.Application):
    def __init__(self, url: str) -> None:
        super().__init__(application_id=APP_ID + ".Dispatcher", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.url = url

    def do_activate(self) -> None:
        install_css()
        pm = ProfileManager(Settings.load(), MetaStore())
        DispatcherWindow(self, pm, self.url).present()


def run_dispatcher(url: str) -> int:
    sanitize_process_env()
    return DispatcherApp(url).run([sys.argv[0]])

