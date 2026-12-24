"""Cửa sổ chính: sidebar danh sách profile + trang Tổng quan / chi tiết profile."""
from __future__ import annotations

import datetime as _dt
import os
import subprocess

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .. import APP_ID, browsers, cli_auth, integration, terminal
from ..profiles import ProfileError, ProfileManager
from ..util import notify, open_path
from .common import (confirm, defer, error_dialog, icon_button, pill, profile_image, run_async, set_image,
                     string_combo, text_button, toast)
from .dialogs import CreateProfileDialog, export_dialog, import_dialog, remove_dialog, rename_dialog
from .profile_page import ProfilePage
from .sessions_page import SessionsPage, cli_meta
from .cli_login import CliLoginDialog
from .terminal_view import HAVE_VTE, TerminalWindow

DASHBOARD = "__dashboard__"
SESSIONS = "__sessions__"
SPECIAL = (DASHBOARD, SESSIONS)


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        box = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6, margin_start=4, margin_end=4)
        overlay = Gtk.Overlay()
        self.img = profile_image("", 36)
        overlay.set_child(self.img)
        self.dot = Gtk.Image(icon_name="media-record-symbolic", pixel_size=12, halign=Gtk.Align.END,
                             valign=Gtk.Align.END, visible=False)
        self.dot.add_css_class("running-dot")
        overlay.add_overlay(self.dot)
        box.append(overlay)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        self.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.title.add_css_class("heading")
        self.sub = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.sub.add_css_class("dim-label")
        self.sub.add_css_class("sidebar-subtitle")
        v.append(self.title)
        v.append(self.sub)
        box.append(v)
        self.star = Gtk.Image(icon_name="starred-symbolic", visible=False,
                              tooltip_text="Đang nhận liên kết đăng nhập claude://")
        self.star.add_css_class("route-star")
        box.append(self.star)
        self.set_child(box)
        self.search_text = key


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, pm: ProfileManager) -> None:
        super().__init__(application=app, title="Claude Profile Manager", default_width=1180, default_height=820)
        self.pm = pm
        self.running: dict[str, list[int]] = {}
        self.route = ""
        self.cli_state: dict[str, bool] = {}
        self.logs: list[str] = []
        self.current = DASHBOARD
        self._names: list[str] = []
        self._timer = 0
        self._suppress_select = False
        self.set_icon_name(APP_ID)

        self.toast_overlay = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView(min_sidebar_width=260, max_sidebar_width=340)
        self.toast_overlay.set_child(self.split)
        self.set_content(self.toast_overlay)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

        self.split.set_sidebar(Adw.NavigationPage(title="Claude Profiles", child=self._build_sidebar()))
        self.content_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.dashboard = self._build_dashboard()
        self.content_stack.add_named(self.dashboard, "dashboard")
        self.page = ProfilePage(self)
        self.content_stack.add_named(self.page, "profile")
        self.sessions_page = SessionsPage(self)
        self.content_stack.add_named(self.sessions_page, "sessions")
        self.content_page = Adw.NavigationPage(title="Tổng quan", child=self.content_stack)
        self.split.set_content(self.content_page)

        self._install_actions()
        self.refresh(select=DASHBOARD)
        self.restart_timer()
        self.connect("close-request", lambda *_: (self._stop_timer(), False)[1])

    # ------------------------------------------------------------- sidebar
    def _build_sidebar(self) -> Gtk.Widget:
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        new_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Profile mới (Ctrl+N)",
                             action_name="win.new")
        header.pack_start(new_btn)
        menu = Gio.Menu()
        s1 = Gio.Menu()
        s1.append("Khôi phục từ file sao lưu…", "win.import")
        s1.append("Làm mới", "win.refresh")
        menu.append_section(None, s1)
        s2 = Gio.Menu()
        s2.append("Cài đặt", "app.preferences")
        s2.append("Phím tắt", "app.shortcuts")
        s2.append("Giới thiệu", "app.about")
        menu.append_section(None, s2)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text="Menu chính"))
        tv.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.search = Gtk.SearchEntry(placeholder_text="Tìm profile…", margin_start=10, margin_end=10,
                                      margin_bottom=6)
        self.search.connect("search-changed", lambda *_: self.listbox.invalidate_filter())
        box.append(self.search)
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.set_filter_func(self._filter)
        self.listbox.connect("row-selected", self._on_row_selected)
        # menu chuột phải / nhấn giữ trên từng profile
        ctx = Gio.Menu()
        for section in ((("Mở Claude Desktop", "win.launch"), ("Claude Code CLI", "win.cli")),
                        (("Nhân bản…", "win.duplicate"), ("Đổi tên…", "win.rename"), ("Sao lưu…", "win.export")),
                        (("Xóa profile…", "win.remove"),)):
            sec = Gio.Menu()
            for label, action in section:
                sec.append(label, action)
            ctx.append_section(None, sec)
        self.ctx_popover = Gtk.PopoverMenu(menu_model=ctx, has_arrow=False, halign=Gtk.Align.START)
        self.ctx_popover.set_parent(self.listbox)
        click = Gtk.GestureClick(button=3)
        click.connect("pressed", lambda _g, _n, x, y: self._sidebar_menu(x, y))
        self.listbox.add_controller(click)
        hold = Gtk.GestureLongPress()
        hold.connect("pressed", lambda _g, x, y: self._sidebar_menu(x, y))
        self.listbox.add_controller(hold)
        sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.listbox)
        box.append(sw)
        tv.set_content(box)
        return tv

    def _sidebar_menu(self, x: float, y: float) -> None:
        row = self.listbox.get_row_at_y(int(y))
        if not isinstance(row, SidebarRow) or row.key in SPECIAL:
            return
        self.select(row.key)  # các action win.* dùng profile đang chọn
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self.ctx_popover.set_pointing_to(rect)
        self.ctx_popover.popup()

    def _filter(self, row: SidebarRow) -> bool:
        q = self.search.get_text().strip().lower()
        return not q or row.key in SPECIAL or q in row.search_text.lower()

    def _on_row_selected(self, _lb, row: SidebarRow | None) -> None:
        if self._suppress_select or row is None:
            return
        self._show(row.key)
        self.split.set_show_content(True)

    def _show(self, key: str) -> None:
        self.current = key
        if key == SESSIONS:
            self.content_stack.set_visible_child_name("sessions")
            self.content_page.set_title("Sessions")
            self.sessions_page.reload()
        elif key == DASHBOARD or key not in self._names:
            self.current = DASHBOARD
            self.content_stack.set_visible_child_name("dashboard")
            self.content_page.set_title("Tổng quan")
            self._update_dashboard()
        else:
            self.page.set_profile(key)
            self.content_stack.set_visible_child_name("profile")
            self.content_page.set_title(self.page.profile.display_name if self.page.profile else key)
        self._update_actions()

    # ----------------------------------------------------------- dashboard
    def _build_dashboard(self) -> Gtk.Widget:
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Tổng quan", subtitle="Claude Desktop & Claude Code CLI"))
        tv.add_top_bar(header)
        self.int_banner = Adw.Banner(title="Chưa cài popup chọn profile khi đăng nhập & mục App Menu của app",
                                     button_label="Cài đặt")
        self.int_banner.connect("button-clicked", lambda *_: self._install_integration())
        tv.add_top_bar(self.int_banner)

        page = Adw.PreferencesPage()
        original = Adw.PreferencesGroup(title="Claude gốc")
        self.default_row = Adw.ActionRow(title="Claude (mặc định)")
        self.default_icon = Gtk.Image(pixel_size=32)
        self.default_row.add_prefix(self.default_icon)
        self.default_row.add_suffix(icon_button("folder-open-symbolic", "Mở thư mục",
                                                lambda: open_path(self.pm.s.default_data_dir)))
        self.default_row.add_suffix(icon_button("emblem-system-symbolic", "Sửa icon và mục App Menu của Claude gốc",
                                                lambda: self.repair("default")))
        self.default_row.add_suffix(text_button("Mở", lambda: self.launch("default")))
        original.add(self.default_row)
        page.add(original)

        g = Adw.PreferencesGroup(title="Liên kết đăng nhập claude://",
                                 description="Ứng dụng nhận token khi bạn đăng nhập Claude trên trình duyệt. "
                                             "Chọn 'Popup' để được hỏi mỗi lần.")
        self.route_combo = string_combo("Mở bằng", [])
        self._route_keys: list[str] = []
        self._route_labels: list[str] = []
        self._route_loading = False
        self.route_combo.connect("notify::selected", self._on_route_combo)
        g.add(self.route_combo)
        page.add(g)

        self.dash_group = Adw.PreferencesGroup(title="Profile")
        self.dash_group.set_header_suffix(text_button("Profile mới", lambda: self.activate_action("win.new", None),
                                                      icon="list-add-symbolic", css="flat"))
        self.dash_rows: list[Gtk.Widget] = []
        page.add(self.dash_group)

        self.log_group = Adw.PreferencesGroup(title="Hoạt động gần đây")
        self.log_rows: list[Gtk.Widget] = []
        page.add(self.log_group)
        tv.set_content(page)
        return tv

    def _on_route_combo(self, *_a) -> None:
        if self._route_loading:
            return
        idx = self.route_combo.get_selected()
        if 0 <= idx < len(self._route_keys):
            key = self._route_keys[idx]
            if key.startswith("other:") or key == self.route:
                return
            # KHÔNG xử lý đồng bộ: handler này chạy bên trong gtk_single_selection_set_selected của
            # chính combo; set_route → _update_dashboard → set_model() giải phóng selection model cũ
            # khi GTK còn dùng nó → SIGSEGV (đã tái hiện bằng tools/repro_combo.py).
            defer(self.set_route, key)

    def _update_dashboard(self) -> None:
        self.int_banner.set_revealed(not integration.dispatcher_is_ours(self.pm.s))
        self.default_row.set_subtitle(self.pm.s.default_data_dir)
        set_image(self.default_icon, self.pm.s.resolved_base_icon)
        self.dash_group.set_description("" if self._names else "Chưa có profile riêng.")
        # route combo
        keys = ["popup", "default"] + self._names
        labels = ["Popup chọn profile mỗi lần đăng nhập", "Claude gốc"] + [
            f"Profile: {self.pm.store.get(n).get('display_name') or n}" for n in self._names]
        if self.route not in keys:
            keys.append(self.route or "")
            labels.append(f"Khác: {self.route.replace('other:', '')}" if self.route else "(chưa đặt)")
        self._route_loading = True
        try:
            if labels != self._route_labels:  # chỉ thay model khi danh sách thực sự đổi
                self._route_labels = labels
                self.route_combo.set_model(Gtk.StringList.new(labels))
            self._route_keys = keys
            self.route_combo.set_selected(keys.index(self.route))
        finally:
            self._route_loading = False
        # profile rows
        for r in self.dash_rows:
            self.dash_group.remove(r)
        self.dash_rows = []
        for n in self._names:
            p = self.pm.get(n)
            pids = self.running.get(n, [])
            row = Adw.ActionRow(title=p.display_name, activatable=True)
            bits = [n] if p.display_name != n else []
            bits.append(f"đang chạy ({len(pids)})" if pids else "đã dừng")
            st = self.cli_state.get(n)
            if st is not None:
                bits.append("CLI ✔" if st else "CLI chưa đăng nhập")
            row.set_subtitle(" · ".join(bits))
            row.add_prefix(profile_image(p.icon_path, 32))
            if p.is_route_default:
                row.add_suffix(pill("claude://"))
            if st is False:
                row.add_suffix(icon_button("dialog-password-symbolic", "Đăng nhập Claude Code CLI…",
                                           lambda n=n: self.cli_login(n)))
            row.add_suffix(icon_button("utilities-terminal-symbolic", "Mở Claude Code CLI", lambda n=n: self.open_cli(n)))
            if pids:  # đang chạy → chỉ hiện nút Dừng; đã dừng → chỉ hiện nút Mở
                row.add_suffix(icon_button("media-playback-stop-symbolic", "Dừng", lambda n=n: self.stop(n)))
            else:
                row.add_suffix(icon_button("media-playback-start-symbolic", "Mở Claude Desktop",
                                           lambda n=n: self.launch(n)))
            row.add_suffix(icon_button("user-trash-symbolic", "Xóa profile…", lambda n=n: remove_dialog(self, n)))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, n=n: self.select(n))
            self.dash_group.add(row)
            self.dash_rows.append(row)
        # log
        for r in self.log_rows:
            self.log_group.remove(r)
        self.log_rows = []
        for line in (self.logs[-12:][::-1] or ["Chưa có hoạt động nào trong phiên này."]):
            r = Adw.ActionRow(title=line, title_lines=2)
            self.log_group.add(r)
            self.log_rows.append(r)

    # ------------------------------------------------------------- refresh
    def refresh(self, select: str | None = "") -> None:
        """Tải lại danh sách. select='' giữ lựa chọn hiện tại; None về Tổng quan."""
        target = self.current if select == "" else (select or DASHBOARD)
        self.pm.store.reload()
        self._names = self.pm.discover()
        self.running = self.pm.running()
        self.route = self.pm.route_target()
        self._rebuild_sidebar()
        if target not in self._names and target != SESSIONS:
            target = DASHBOARD
        self.select(target)

    def select(self, key: str) -> None:
        row = self._row_for(key)
        self._suppress_select = True
        self.listbox.select_row(row)
        self._suppress_select = False
        self._show(key)
        if row and key not in SPECIAL:
            self.split.set_show_content(True)

    def _row_for(self, key: str) -> SidebarRow | None:
        child = self.listbox.get_first_child()
        while child:
            if isinstance(child, SidebarRow) and child.key == key:
                return child
            child = child.get_next_sibling()
        return None

    def _rebuild_sidebar(self) -> None:
        self._suppress_select = True
        child = self.listbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            if isinstance(child, Gtk.ListBoxRow):  # popover menu chuột phải cũng là con của listbox
                self.listbox.remove(child)
            child = nxt
        dash = SidebarRow(DASHBOARD)
        dash.img.set_from_icon_name("view-grid-symbolic")
        dash.img.set_pixel_size(24)
        dash.title.set_text("Tổng quan")
        dash.sub.set_text(f"{len(self._names)} profile")
        self.listbox.append(dash)
        sess = SidebarRow(SESSIONS)
        sess.img.set_from_icon_name("document-open-recent-symbolic")
        sess.img.set_pixel_size(24)
        sess.title.set_text("Sessions")
        sess.sub.set_text("Chép & đồng bộ giữa các profile")
        sess.set_tooltip_text("Session tab Code & CLI của mọi profile (Ctrl+E)")
        self.listbox.append(sess)
        for n in self._names:
            row = SidebarRow(n)
            drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
            drop.connect("drop", lambda _t, value, _x, _y, n=n: self._drop_session(n, value))
            row.add_controller(drop)
            self.listbox.append(row)
        self._suppress_select = False
        self._update_sidebar_rows()

    def _update_sidebar_rows(self) -> None:
        child = self.listbox.get_first_child()
        while child:
            if isinstance(child, SidebarRow) and child.key not in SPECIAL:
                n = child.key
                meta = self.pm.store.get(n)
                disp = meta.get("display_name") or n
                child.title.set_text(disp)
                pids = self.running.get(n, [])
                bits = [n] if disp != n else []
                bits.append("Đang chạy" if pids else "Đã dừng")
                st = self.cli_state.get(n)
                if st is not None:
                    bits.append("CLI ✔" if st else "CLI ✘")
                child.sub.set_text(" · ".join(bits))
                child.search_text = f"{n} {disp} {meta.get('note', '')}"
                child.dot.set_visible(bool(pids))
                child.star.set_visible(self.route == n)
                set_image(child.img, self.pm.icon_path(n))
            child = child.get_next_sibling()

    def restart_timer(self) -> None:
        self._stop_timer()
        secs = max(1, int(self.pm.s.auto_refresh_seconds or 3))
        self._timer = GLib.timeout_add_seconds(secs, self._tick)

    def _stop_timer(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _tick(self) -> bool:
        try:
            names = self.pm.discover()
            if names != self._names:
                self.refresh()
                return True
            running = self.pm.running()
            route = self.pm.route_target()
            if running != self.running or route != self.route:
                self.running, self.route = running, route
                self._update_sidebar_rows()
                if self.current == DASHBOARD:
                    self._update_dashboard()
                elif self.current not in SPECIAL and self.page.profile:
                    self.page.profile = self.pm.get(self.current)
                    self.page.update_view()
                self._update_actions()
        except Exception as e:  # noqa: BLE001 — timer không được chết
            print("tick error:", e)
        return True

    # -------------------------------------------------------------- actions
    def _install_actions(self) -> None:
        def add(name, cb):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_: cb())
            self.add_action(a)
            return a

        add("new", lambda: CreateProfileDialog(self).present(self))
        add("import", lambda: import_dialog(self))
        add("refresh", lambda: (self.refresh(), toast(self, "Đã làm mới")))
        add("search", lambda: self.search.grab_focus())
        add("sessions", lambda: self.select(SESSIONS))
        add("sync", lambda: self.sessions_page.open_sync())
        self._profile_actions = {
            "duplicate": add("duplicate", lambda: CreateProfileDialog(self, source=self.current).present(self)),
            "rename": add("rename", lambda: rename_dialog(self, self.current)),
            "export": add("export", lambda: export_dialog(self, self.current)),
            "repair": add("repair", lambda: self.repair(self.current)),
            "open-data": add("open-data", lambda: self.open_data(self.current)),
            "remove": add("remove", lambda: remove_dialog(self, self.current)),
            "launch": add("launch", lambda: self.launch(self.current)),
            "cli": add("cli", lambda: self.open_cli(self.current)),
        }

    def _update_actions(self) -> None:
        is_profile = self.current not in SPECIAL
        for name, a in self._profile_actions.items():
            a.set_enabled(is_profile)
        if is_profile:
            self._profile_actions["rename"].set_enabled(not self.running.get(self.current))

    # ------------------------------------------------------ kéo-thả session
    def _drop_session(self, name: str, value) -> bool:
        s = self.sessions_page.lookup(str(value or ""))
        if not s:
            return False
        defer(self.sessions_page.copy, s, name)  # mở hộp thoại sau khi kết thúc tín hiệu kéo-thả
        return True

    def set_drop_mode(self, session) -> None:
        """Đang kéo session: tô viền các profile nhận được (khác profile nguồn); None = kết thúc kéo."""
        if session is not None and self.split.get_collapsed():
            self.split.set_show_content(False)  # màn hẹp: hiện thanh bên để thả
        child = self.listbox.get_first_child()
        while child:
            if isinstance(child, SidebarRow) and child.key not in SPECIAL:
                ok = session is not None and child.key in self.sessions_page.targets(session)
                if ok:
                    child.add_css_class("drop-candidate")
                else:
                    child.remove_css_class("drop-candidate")
            child = child.get_next_sibling()

    # ------------------------------------------------------------ helpers
    def log(self, msg: str) -> None:
        stamp = _dt.datetime.now().strftime("%H:%M:%S")
        self.logs.append(f"{stamp}  {msg}")
        self.logs = self.logs[-200:]
        if self.current == DASHBOARD:
            GLib.idle_add(lambda: (self._update_dashboard(), False)[1])

    def _notify(self, title: str, body: str) -> None:
        if self.pm.s.notifications and not self.is_active():
            notify(title, body)

    def set_cli_state(self, name: str, ok: bool) -> None:
        if self.cli_state.get(name) != ok:
            self.cli_state[name] = ok
            self._update_sidebar_rows()
            if self.current == name:
                self.page.update_view()

    def after_cli_meta_change(self, name: str) -> None:
        """Ghi lại wrapper claude-<tên> nếu đang bật, để đồng bộ env/thư mục mới."""
        if os.path.exists(cli_auth.wrapper_path(self.pm.s, name)):
            try:
                cli_auth.write_wrapper(self.pm.s, name, self.pm.store.get(name))
            except (OSError, FileExistsError) as e:
                self.log(f"[{name}] Không cập nhật được lệnh CLI: {e}")

    def _install_integration(self) -> None:
        try:
            self.pm.ensure_launcher()
            for ln in integration.install(self.pm.s):
                self.log(ln)
            toast(self, "Đã cài popup chọn profile & mục App Menu")
        except OSError as e:
            error_dialog(self, "Không cài được", e)
        self._update_dashboard()

    # ---------------------------------------------------- profile operations
    def launch(self, name: str, url: str = "") -> None:
        try:
            self.pm.launch(name, url)
            self.log(f"[{name}] Mở Claude Desktop" + (f" ({url})" if url else ""))
            toast(self, f"Đang mở Claude ({name})…")
            GLib.timeout_add(1500, lambda: (self._tick(), False)[1])
        except (ProfileError, OSError) as e:
            error_dialog(self, "Không mở được Claude", e)

    def stop(self, name: str) -> None:
        def do():
            run_async(lambda: self.pm.stop(name),
                      lambda n: (self.log(f"[{name}] Đã dừng {n} tiến trình"), toast(self, f"Đã dừng {n} tiến trình"),
                                 self._tick()))

        confirm(self, f"Dừng Claude ({name})?", "Các cửa sổ và phiên Claude Code của profile này sẽ bị đóng.",
                "Dừng", do, destructive=True)

    def set_route(self, target: str) -> None:
        try:
            desk = self.pm.set_route(target)
        except ProfileError as e:
            error_dialog(self, "Không đặt được", e)
            return
        self.route = self.pm.route_target()
        label = {"popup": "popup chọn profile", "default": "Claude gốc"}.get(target, f"profile {target}")
        self.log(f"claude:// → {desk}")
        toast(self, f"Liên kết đăng nhập sẽ mở bằng {label}")
        self._notify("Claude Auth", f"claude:// → {label}")
        self._update_sidebar_rows()
        if self.current == DASHBOARD:
            self._update_dashboard()
        elif self.current not in SPECIAL and self.page.profile:
            self.page.profile = self.pm.get(self.current)
            self.page.update_view()

    def desktop_login(self, name: str) -> None:
        self.set_route(name)
        self.launch(name)
        toast(self, "Hãy bấm đăng nhập trong cửa sổ Claude vừa mở — liên kết sẽ quay về profile này", 6)

    def repair(self, name: str) -> None:
        if name == "default":
            run_async(lambda: integration.repair_default_desktop(self.pm.s),
                      lambda path: (self.log(f"[default] App Menu: {path}"), toast(self, "Đã sửa mục Claude gốc")),
                      lambda e: error_dialog(self, "Không sửa được mục Claude gốc", e))
            return
        run_async(lambda: self.pm.repair(name, log=lambda m: self.log(f"[{name}] {m}")),
                  lambda _p: (self.refresh(select=name), toast(self, "Đã tạo lại icon & shortcut")),
                  lambda e: error_dialog(self, "Không sửa được", e))

    def open_data(self, name: str) -> None:
        d = self.pm.data_dir(name)
        if os.path.isdir(d):
            open_path(d)
        else:
            toast(self, "Thư mục dữ liệu chưa tồn tại")

    # ---------------------------------------------------------------- CLI
    def _cli_binary(self) -> str | None:
        b = cli_auth.find_binary(self.pm.s)
        if not b:
            error_dialog(self, "Không tìm thấy Claude Code CLI",
                         "Cài Claude Code (lệnh `claude`) hoặc chỉ đường dẫn trong Cài đặt → Đường dẫn. "
                         "App cũng tự dùng bản CLI đi kèm Claude Desktop nếu có.")
        return b

    def _prepare_cli(self, name: str) -> dict:
        meta = self.pm.store.get(name)
        d = cli_auth.config_dir(self.pm.s, name, meta)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        return meta

    def cli_login(self, name: str) -> None:
        """Đăng nhập Claude Code CLI cho profile: hộp thoại từng bước (VTE) hoặc terminal ngoài."""
        if HAVE_VTE:
            def done(_ok: bool) -> None:
                if self.current == name:
                    self.page.load_cli_status()

            CliLoginDialog(self, name, on_done=done).present(self)
            return
        b = self._cli_binary()
        if not b:
            return
        meta = self._prepare_cli(name)
        extra = {}
        helper = browsers.write_open_helper(os.path.join(browsers.runtime_dir(), f"browser-{name}.sh"),
                                            meta["cli"].get("login_browser", "private"), meta["cli"].get("browser", ""))
        if helper:
            extra["BROWSER"] = helper
        argv = cli_auth.command_with_env(self.pm.s, name, meta, cli_auth.login_argv(b, meta), extra=extra)
        self.log(f"[{name}] Đăng nhập CLI trong terminal ngoài")
        try:
            terminal.run(argv, preferred=self.pm.s.terminal)
        except FileNotFoundError as e:
            error_dialog(self, "Không mở được terminal", e)

    def cli_logout(self, name: str) -> None:
        b = self._cli_binary()
        if not b:
            return

        def do():
            meta = self._prepare_cli(name)

            def work():
                r = subprocess.run(cli_auth.logout_argv(b), capture_output=True, text=True, timeout=60,
                                   env=cli_auth.build_env(self.pm.s, name, meta), stdin=subprocess.DEVNULL,
                                   cwd=os.path.expanduser("~"))
                return (r.stdout + r.stderr).strip()

            def done(out: str) -> None:
                self.log(f"[{name}] Đăng xuất CLI: {out[:200] or 'xong'}")
                toast(self, "Đã đăng xuất Claude Code CLI")
                if self.current == name:
                    self.page.load_cli_status()

            run_async(work, done, lambda e: error_dialog(self, "Đăng xuất thất bại", e))

        confirm(self, f"Đăng xuất Claude Code CLI ({name})?",
                "Thông tin đăng nhập trong thư mục cấu hình của profile sẽ bị xóa.", "Đăng xuất", do,
                destructive=True)

    def open_cli(self, name: str, args: list[str] | None = None, cwd: str | None = None,
                 title: str = "") -> None:
        """Mở Claude Code CLI với cấu hình của profile ('default' = ~/.claude). args/cwd: ví dụ tiếp tục một
        session (--resume <id>) tại thư mục của nó."""
        b = self._cli_binary()
        if not b:
            return
        meta = cli_meta(self.pm, name) if name == "default" else self._prepare_cli(name)
        workdir = cwd or os.path.expanduser(meta["cli"].get("workdir") or "~")
        argv = cli_auth.command_with_env(self.pm.s, name, meta, [b, *(args or [])])
        self.log(f"[{name}] Mở Claude Code tại {workdir}" + (f" — {title}" if title else ""))
        if not self.pm.s.terminal and HAVE_VTE:
            TerminalWindow(self.get_application(), f"Claude Code — {title or name}", argv, cwd=workdir).present()
            return
        try:
            used = terminal.run(argv, preferred=self.pm.s.terminal, cwd=workdir)
            toast(self, f"Đã mở trong {used}")
        except FileNotFoundError as e:
            error_dialog(self, "Không mở được terminal", e)
