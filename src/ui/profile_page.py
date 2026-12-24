"""Trang chi tiết profile: Tổng quan · Desktop · Claude Code CLI."""
from __future__ import annotations

import os
import tempfile
from typing import TYPE_CHECKING

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from .. import cli_auth, icons
from ..profiles import Profile
from ..util import dir_size, human_size, open_path
from .common import (copy_to_clipboard, defer, error_dialog, hex_from_rgba, icon_button, pill, profile_image,
                     rgba_from_hex, run_async, set_image, string_combo, text_button, tilde, toast)
from .dialogs import CLI_MODE_LABELS, CLI_MODE_VALUES, cli_mode_index, env_var_dialog, seed_dialog

if TYPE_CHECKING:
    from .window import MainWindow

SECRET_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def _status_icon(ok: bool | None) -> Gtk.Image:
    img = Gtk.Image(pixel_size=16)
    _set_status_icon(img, ok)
    return img


def _set_status_icon(img: Gtk.Image, ok: bool | None) -> None:
    for c in ("status-ok", "status-warn", "status-err"):
        img.remove_css_class(c)
    if ok is None:
        img.set_from_icon_name("content-loading-symbolic")
    elif ok:
        img.set_from_icon_name("emblem-ok-symbolic")
        img.add_css_class("status-ok")
    else:
        img.set_from_icon_name("dialog-warning-symbolic")
        img.add_css_class("status-warn")


def _account_details(st: dict) -> str:
    method = {"claude.ai": "Gói Claude", "claudeai": "Gói Claude", "console": "Anthropic Console",
              "apiKey": "API key", "api_key": "API key", "oauth_token": "OAuth token"}.get(
        str(st.get("authMethod") or ""), str(st.get("authMethod") or ""))
    plan = st.get("subscriptionType") or st.get("plan") or ""
    org = st.get("organizationName") or st.get("orgName") or ""
    bits = [b for b in (method, f"gói {plan}" if plan else "", org) if b]
    return " · ".join(bits)


class ProfilePage(Gtk.Box):
    def __init__(self, win: "MainWindow") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.pm = win.pm
        self.name = ""
        self.profile: Profile | None = None
        self._loading = False
        self._status_token = 0
        self._preview_source = 0
        self._preview_path = os.path.join(tempfile.gettempdir(), f"claude-pm-preview-{os.getuid()}.png")

        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        self.launch_btn = text_button("Mở", lambda: self.win.launch(self.name), css="suggested-action",
                                      icon="media-playback-start-symbolic")
        self.launch_btn.set_tooltip_text("Mở Claude Desktop với profile này")
        self.stop_btn = text_button("Dừng", lambda: self.win.stop(self.name), css="destructive-action",
                                    icon="media-playback-stop-symbolic")
        header.pack_start(self.launch_btn)
        header.pack_start(self.stop_btn)
        header.pack_end(self._menu_button())
        rm_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Xóa profile… (Ctrl+Delete)",
                            action_name="win.remove")
        header.pack_end(rm_btn)
        tv.add_top_bar(header)
        bar = Adw.ViewSwitcherBar(stack=self.stack)
        tv.add_bottom_bar(bar)
        self.switcher_bar = bar
        tv.set_content(self.stack)
        self.append(tv)
        tv.set_vexpand(True)

        self.stack.add_titled_with_icon(self._build_overview(), "overview", "Tổng quan", "user-home-symbolic")
        self.stack.add_titled_with_icon(self._build_desktop(), "desktop", "Desktop", "applications-graphics-symbolic")
        self.stack.add_titled_with_icon(self._build_cli(), "cli", "Claude Code CLI", "utilities-terminal-symbolic")

    # ------------------------------------------------------------------ menu
    def _menu_button(self) -> Gtk.MenuButton:
        menu = Gio_menu([
            ("Nhân bản profile…", "win.duplicate"),
            ("Đổi tên…", "win.rename"),
            ("Sao lưu ra file…", "win.export"),
            None,
            ("Tạo lại icon & shortcut", "win.repair"),
            ("Mở thư mục dữ liệu", "win.open-data"),
            None,
            ("Xóa profile…", "win.remove"),
        ])
        return Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, tooltip_text="Thao tác khác")

    # ------------------------------------------------------------- overview
    def _build_overview(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        hero = Adw.PreferencesGroup()
        box = Gtk.Box(spacing=18, margin_top=6, margin_bottom=6)
        self.hero_img = profile_image("", 96)
        box.append(self.hero_img)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
        self.hero_name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.hero_name.add_css_class("profile-hero-name")
        self.hero_sub = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, selectable=True)
        self.hero_sub.add_css_class("dim-label")
        self.pills = Gtk.Box(spacing=6, margin_top=4)
        v.append(self.hero_name)
        v.append(self.hero_sub)
        v.append(self.pills)
        box.append(v)
        hero.add(box)
        page.add(hero)

        quick = Adw.PreferencesGroup(title="Mở nhanh")
        wrap = Adw.WrapBox(child_spacing=8, line_spacing=8)
        wrap.append(text_button("Chat mới", lambda: self.win.launch(
            self.name, "claude://claude.ai/new?surface=chat&source=desktop_action"), icon="mail-message-new-symbolic"))
        wrap.append(text_button("Phiên Code mới", lambda: self.win.launch(
            self.name, "claude://code/new?source=desktop_action"), icon="utilities-terminal-symbolic"))
        wrap.append(text_button("Claude Code CLI", lambda: self.win.open_cli(self.name), icon="utilities-terminal-symbolic"))
        wrap.append(text_button("Thư mục dữ liệu", lambda: self.win.open_data(self.name), icon="folder-open-symbolic"))
        quick.add(wrap)
        page.add(quick)

        auth = Adw.PreferencesGroup(title="Đăng nhập Claude Desktop",
                                    description="Khi đăng nhập trên trình duyệt, liên kết claude:// được mở bằng "
                                                "ứng dụng đang giữ quyền xử lý. Cho profile này nhận trước khi đăng nhập.")
        self.route_row = Adw.ActionRow(title="Liên kết claude://")
        self.route_btn = text_button("Nhận về profile này", lambda: self.win.set_route(self.name))
        self.route_row.add_suffix(self.route_btn)
        auth.add(self.route_row)
        login_row = Adw.ActionRow(title="Đăng nhập Desktop ngay",
                                  subtitle="Chuyển claude:// về profile này rồi mở cửa sổ Claude để đăng nhập")
        login_row.add_suffix(text_button("Đăng nhập", lambda: self.win.desktop_login(self.name),
                                         css="suggested-action"))
        auth.add(login_row)
        page.add(auth)

        comp = Adw.PreferencesGroup(title="Thành phần")
        self.data_row = Adw.ActionRow(title="Dữ liệu (user-data-dir)", subtitle_selectable=True)
        self.data_status = _status_icon(None)
        self.data_row.add_prefix(self.data_status)
        self.size_lbl = Gtk.Label()
        self.size_lbl.add_css_class("dim-label")
        self.data_row.add_suffix(self.size_lbl)
        self.data_row.add_suffix(icon_button("folder-open-symbolic", "Mở thư mục", lambda: self.win.open_data(self.name)))
        comp.add(self.data_row)
        self.menu_row, self.menu_status = self._comp_row(comp, "Mục App Menu")
        self.shortcut_row, self.shortcut_status = self._comp_row(comp, "Shortcut ngoài Desktop")
        self.icon_row, self.icon_status = self._comp_row(comp, "Icon")
        self.proc_row = Adw.ActionRow(title="Tiến trình")
        comp.add(self.proc_row)
        self.repair_banner = Adw.ActionRow(title="Thiếu thành phần",
                                           subtitle="Tạo lại icon và .desktop để profile hiện trong App Menu")
        self.repair_banner.add_prefix(_status_icon(False))
        self.repair_banner.add_suffix(text_button("Sửa ngay", lambda: self.win.repair(self.name)))
        comp.add(self.repair_banner)
        page.add(comp)

        info = Adw.PreferencesGroup(title="Thông tin")
        self.created_row = Adw.ActionRow(title="Ngày tạo")
        info.add(self.created_row)
        self.note_row = Adw.ActionRow(title="Ghi chú", subtitle_selectable=True)
        info.add(self.note_row)
        page.add(info)

        manage = Adw.PreferencesGroup(title="Quản lý profile")
        dup = Adw.ActionRow(title="Nhân bản", subtitle="Tạo profile mới từ profile này (cấu hình hoặc toàn bộ)")
        dup.add_suffix(text_button("Nhân bản…", lambda: self.win.activate_action("win.duplicate", None)))
        manage.add(dup)
        self.rename_row = Adw.ActionRow(title="Đổi tên", subtitle="Chuyển dữ liệu, icon, CLI và claude:// sang tên mới")
        self.rename_btn = text_button("Đổi tên…", lambda: self.win.activate_action("win.rename", None))
        self.rename_row.add_suffix(self.rename_btn)
        manage.add(self.rename_row)
        exp = Adw.ActionRow(title="Sao lưu", subtitle="Xuất ra file .tar.gz để khôi phục hoặc chuyển máy")
        exp.add_suffix(text_button("Sao lưu…", lambda: self.win.activate_action("win.export", None)))
        manage.add(exp)
        page.add(manage)

        danger = Adw.PreferencesGroup(title="Vùng nguy hiểm")
        rm = Adw.ActionRow(title="Xóa profile",
                           subtitle="Gỡ dữ liệu, icon, shortcut, cấu hình claude:// (có xem trước, tùy chọn giữ dữ liệu)")
        rm.add_prefix(Gtk.Image(icon_name="user-trash-symbolic"))
        rm.add_suffix(text_button("Xóa…", lambda: self.win.activate_action("win.remove", None),
                                  css="destructive-action"))
        danger.add(rm)
        page.add(danger)
        return page

    def _comp_row(self, group: Adw.PreferencesGroup, title: str) -> tuple[Adw.ActionRow, Gtk.Image]:
        row = Adw.ActionRow(title=title, subtitle_selectable=True)
        st = _status_icon(None)
        row.add_prefix(st)
        group.add(row)
        return row, st

    # -------------------------------------------------------------- desktop
    def _build_desktop(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        prev = Adw.PreferencesGroup()
        self.preview_img = profile_image("", 128)
        self.preview_img.set_halign(Gtk.Align.CENTER)
        prev.add(self.preview_img)
        page.add(prev)

        g = Adw.PreferencesGroup(title="Hiển thị",
                                 description="Áp dụng cho App Menu, shortcut Desktop và icon trên thanh dock.")
        self.d_display = Adw.EntryRow(title="Tên hiển thị")
        self.d_letter = Adw.EntryRow(title="Chữ trên huy hiệu (1–2 ký tự, trống = chữ đầu của tên)")
        self.d_color_auto = Adw.SwitchRow(title="Màu tự động")
        self.d_color_row = Adw.ActionRow(title="Màu huy hiệu")
        self.d_color = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        self.d_color_row.add_suffix(self.d_color)
        self.d_color_row.set_activatable_widget(self.d_color)
        self.d_color_auto.bind_property("active", self.d_color_row, "sensitive",
                                        GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.INVERT_BOOLEAN)
        self.d_note = Adw.EntryRow(title="Ghi chú (hiện ở Comment của .desktop)")
        self.d_shortcut = Adw.SwitchRow(title="Shortcut ngoài Desktop")
        self.d_args = Adw.EntryRow(title="Tham số chạy thêm (vd: --ozone-platform=wayland)")
        for w in (self.d_display, self.d_letter, self.d_color_auto, self.d_color_row, self.d_note,
                  self.d_shortcut, self.d_args):
            g.add(w)
        for w in (self.d_letter,):
            w.connect("changed", lambda *_: self._schedule_preview())
        self.d_color.connect("notify::rgba", lambda *_: self._schedule_preview())
        self.d_color_auto.connect("notify::active", lambda *_: self._schedule_preview())
        page.add(g)

        actions = Adw.PreferencesGroup()
        box = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        box.append(text_button("Hoàn tác", lambda: self._load_desktop()))
        box.append(text_button("Lưu & áp dụng", self._save_desktop, css="suggested-action"))
        actions.add(box)
        page.add(actions)
        return page

    def _load_desktop(self) -> None:
        p = self.profile
        if not p:
            return
        m = p.meta
        self._loading = True
        self.d_display.set_text(m.get("display_name", ""))
        self.d_letter.set_text(m.get("letter", ""))
        self.d_color_auto.set_active(not m.get("color"))
        self.d_color.set_rgba(rgba_from_hex(m.get("color") or icons.read_badge_color(p.icon_path) or "#8b5cf6"))
        self.d_note.set_text(m.get("note", ""))
        self.d_shortcut.set_active(p.has_user_desktop)
        self.d_args.set_text(m.get("extra_args", ""))
        self._loading = False
        set_image(self.preview_img, p.icon_path)

    def _schedule_preview(self) -> None:
        if self._loading or not self.profile:
            return
        if self._preview_source:
            GLib.source_remove(self._preview_source)
        self._preview_source = GLib.timeout_add(250, self._render_preview)

    def _render_preview(self) -> bool:
        self._preview_source = 0
        p = self.profile
        if not p:
            return False
        color = "" if self.d_color_auto.get_active() else hex_from_rgba(self.d_color.get_rgba())
        if not color:
            color = p.meta.get("color") or icons.read_badge_color(p.icon_path) or ""
        try:
            icons.render_icon(p.name, self._preview_path, base_icon=self.pm.s.base_icon, icon_dir=self.pm.s.icon_dir,
                              font_path=self.pm.s.font_path, color=color, letter=self.d_letter.get_text().strip())
            set_image(self.preview_img, self._preview_path)
        except Exception:  # noqa: BLE001 — chỉ là xem trước
            pass
        return False

    def _save_desktop(self) -> None:
        p = self.profile
        if not p:
            return
        letter = self.d_letter.get_text().strip()[:2]
        color = "" if self.d_color_auto.get_active() else hex_from_rgba(self.d_color.get_rgba())
        old_color = p.meta.get("color", "")
        changes = dict(display_name=self.d_display.get_text().strip(), letter=letter,
                       note=self.d_note.get_text().strip(), extra_args=self.d_args.get_text().strip())
        if color != old_color or self.d_color_auto.get_active():
            changes["color"] = color
        name = p.name
        shortcut = self.d_shortcut.get_active()

        def work():
            return self.pm.update_meta(name, desktop_shortcut=shortcut, log=lambda m: self.win.log(f"[{name}] {m}"),
                                       **changes)

        run_async(work, lambda _p: (self.win.refresh(select=name), toast(self.win, "Đã lưu và tạo lại .desktop")),
                  lambda e: error_dialog(self.win, "Không lưu được", e))

    # ------------------------------------------------------------------ cli
    def _build_cli(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        # --- tài khoản
        g = Adw.PreferencesGroup(title="Tài khoản Claude Code",
                                 description="Mỗi profile đăng nhập Claude Code bằng tài khoản riêng, độc lập với "
                                             "Claude Desktop và với các profile khác.")
        self.cli_spinner = Adw.Spinner(visible=False)
        hs = Gtk.Box(spacing=6)
        hs.append(self.cli_spinner)
        hs.append(icon_button("view-refresh-symbolic", "Kiểm tra lại", self.load_cli_status))
        g.set_header_suffix(hs)
        self.cli_status_row = Adw.ActionRow(title="Đang kiểm tra…", subtitle_selectable=True)
        self.cli_status_icon = _status_icon(None)
        self.cli_status_row.add_prefix(self.cli_status_icon)
        self.cli_logout_btn = text_button("Đăng xuất", lambda: self.win.cli_logout(self.name))
        self.cli_login_btn = text_button("Đăng nhập…", lambda: self.win.cli_login(self.name), css="suggested-action")
        self.cli_status_row.add_suffix(self.cli_logout_btn)
        self.cli_status_row.add_suffix(self.cli_login_btn)
        g.add(self.cli_status_row)
        how = Adw.ExpanderRow(title="Cách hoạt động", subtitle="Đăng nhập được lưu ở đâu, dùng thế nào")
        how.add_prefix(Gtk.Image(icon_name="help-about-symbolic"))
        self.how_lbl = Gtk.Label(xalign=0, wrap=True, selectable=True, margin_top=10, margin_bottom=10,
                                 margin_start=12, margin_end=12)
        how.add_row(self.how_lbl)
        g.add(how)
        page.add(g)

        # --- sử dụng
        g4 = Adw.PreferencesGroup(title="Dùng Claude Code với profile này")
        self.open_row = Adw.ActionRow(title="Mở Claude Code", subtitle_selectable=True)
        self.open_row.add_prefix(Gtk.Image(icon_name="utilities-terminal-symbolic"))
        self.workdir_btn = icon_button("folder-symbolic", "Đổi thư mục làm việc", lambda: self._pick_folder(
            lambda p: self._cli_meta_changed(workdir=p)))
        self.workdir_reset = icon_button("edit-clear-symbolic", "Về thư mục nhà",
                                         lambda: self._cli_meta_changed(workdir=""))
        self.open_cli_btn = text_button("Mở", lambda: self.win.open_cli(self.name))
        for w in (self.workdir_reset, self.workdir_btn, self.open_cli_btn):
            self.open_row.add_suffix(w)
        g4.add(self.open_row)
        self.c_wrapper = Adw.SwitchRow(title="Lệnh terminal")
        self.c_wrapper.connect("notify::active", lambda *_: self._loading or self._defer(self._wrapper_toggled))
        self.wrapper_copy = icon_button("edit-copy-symbolic", "Sao chép tên lệnh", lambda: copy_to_clipboard(
            self, os.path.basename(cli_auth.wrapper_path(self.pm.s, self.name))))
        self.c_wrapper.add_suffix(self.wrapper_copy)
        g4.add(self.c_wrapper)
        snippet = Adw.ActionRow(title="Dùng trong terminal đang mở",
                                subtitle="Sao chép lệnh export, dán vào terminal rồi chạy `claude` như bình thường")
        snippet.add_suffix(icon_button("edit-copy-symbolic", "Sao chép", lambda: copy_to_clipboard(
            self, cli_auth.shell_snippet(self.pm.s, self.name, self.pm.store.get(self.name)))))
        g4.add(snippet)
        page.add(g4)

        # --- biến môi trường
        self.env_group = Adw.PreferencesGroup(title="Biến môi trường riêng",
                                              description="Áp dụng mỗi khi chạy Claude Code của profile này "
                                                          "(vd: ANTHROPIC_MODEL, HTTPS_PROXY, ANTHROPIC_BASE_URL).")
        self.env_group.set_header_suffix(icon_button("list-add-symbolic", "Thêm biến",
                                                     lambda: env_var_dialog(self.win, self.name,
                                                                            on_saved=self._load_cli)))
        self.env_rows: list[Gtk.Widget] = []
        page.add(self.env_group)

        # --- nâng cao
        g3 = Adw.PreferencesGroup(title="Nâng cao")
        self.c_mode = string_combo("Nơi lưu đăng nhập & cấu hình", CLI_MODE_LABELS)
        self.c_mode.connect("notify::selected", lambda *_: self._loading or self._defer(self._mode_changed))
        g3.add(self.c_mode)
        self.c_custom = Adw.EntryRow(title="Đường dẫn tùy chọn", show_apply_button=True)
        self.c_custom.connect("apply", lambda r: self._cli_meta_changed(custom_dir=r.get_text().strip(), status=True))
        self.c_custom.add_suffix(icon_button("folder-symbolic", "Chọn thư mục", lambda: self._pick_folder(
            lambda p: (self.c_custom.set_text(p), self._cli_meta_changed(custom_dir=p, status=True)))))
        g3.add(self.c_custom)
        self.cli_dir_row = Adw.ActionRow(title="Thư mục (CLAUDE_CONFIG_DIR)", subtitle_selectable=True)
        self.cli_dir_row.add_suffix(icon_button("folder-open-symbolic", "Mở thư mục", self._open_cli_dir))
        g3.add(self.cli_dir_row)
        seed = Adw.ActionRow(title="Sao chép cấu hình từ ~/.claude",
                             subtitle="settings.json, CLAUDE.md, agents, commands, skills, MCP — không gồm đăng nhập")
        seed.add_suffix(text_button("Sao chép…", lambda: seed_dialog(self.win, self.name)))
        self.seed_row = seed
        g3.add(seed)
        self.cli_bin_row = Adw.ActionRow(title="Chương trình Claude Code", subtitle_selectable=True)
        g3.add(self.cli_bin_row)
        page.add(g3)
        return page

    def _pick_folder(self, cb) -> None:
        fd = Gtk.FileDialog(title="Chọn thư mục")

        def done(dlg, res):
            try:
                f = dlg.select_folder_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                cb(f.get_path())

        fd.select_folder(self.win, None, done)

    def _open_cli_dir(self) -> None:
        d = cli_auth.effective_config_dir(self.pm.s, self.name, self.pm.store.get(self.name))
        os.makedirs(d, mode=0o700, exist_ok=True)
        open_path(d)

    def _cli_meta_changed(self, status: bool = False, **changes) -> None:
        if self._loading or not self.name:
            return
        self.pm.store.update(self.name, cli=changes)
        self.win.after_cli_meta_change(self.name)
        self._load_cli()
        if status:
            self.load_cli_status()

    def _defer(self, fn, *args) -> None:
        """defer() nhưng bỏ qua nếu người dùng đã chuyển sang profile khác trước khi chạy."""
        name = self.name
        defer(lambda: fn(*args) if self.name == name else None)

    def _cli_meta_changed_kw(self, changes: dict) -> None:
        self._cli_meta_changed(**changes)

    def _mode_changed(self) -> None:
        if self._loading:
            return
        mode = CLI_MODE_VALUES[self.c_mode.get_selected()]
        self.c_custom.set_visible(mode == "custom")
        if mode == "custom" and not self.c_custom.get_text().strip():
            return  # chờ người dùng nhập đường dẫn
        self._cli_meta_changed(mode=mode, status=True)

    def _wrapper_toggled(self) -> None:
        if self._loading:
            return
        meta = self.pm.store.get(self.name)
        try:
            if self.c_wrapper.get_active():
                path = cli_auth.write_wrapper(self.pm.s, self.name, meta)
                self.pm.store.update(self.name, cli={"wrapper": True})
                toast(self.win, f"Đã tạo lệnh {os.path.basename(path)}")
            else:
                cli_auth.remove_wrapper(self.pm.s, self.name)
                self.pm.store.update(self.name, cli={"wrapper": False})
                toast(self.win, "Đã gỡ lệnh terminal")
        except (OSError, PermissionError, FileExistsError) as e:
            error_dialog(self.win, "Không thay đổi được lệnh terminal", e)
        self._load_cli()

    def _load_cli(self) -> None:
        if not self.name:
            return
        meta = self.pm.store.get(self.name)
        cli = meta["cli"]
        mode = cli.get("mode", "isolated")
        self._loading = True
        self.c_mode.set_selected(cli_mode_index(meta))
        self.c_custom.set_text(cli.get("custom_dir", ""))
        self.c_custom.set_visible(mode == "custom")
        self.seed_row.set_visible(mode != "shared")
        wpath = cli_auth.wrapper_path(self.pm.s, self.name)
        cmd = os.path.basename(wpath)
        self.c_wrapper.set_active(os.path.exists(wpath))
        self.c_wrapper.set_title(f"Lệnh terminal `{cmd}`")
        self.c_wrapper.set_subtitle(f"Gõ `{cmd}` ở terminal bất kỳ = `claude` với tài khoản của profile này "
                                    f"(tạo trong {tilde(self.pm.s.wrapper_dir)})")
        self.wrapper_copy.set_visible(os.path.exists(wpath))
        self._loading = False
        workdir = cli.get("workdir", "")
        self.open_row.set_subtitle("Thư mục làm việc: " + (tilde(workdir) if workdir else "~ (thư mục nhà)"))
        self.workdir_reset.set_visible(bool(workdir))
        cdir = cli_auth.effective_config_dir(self.pm.s, self.name, meta)
        self.cli_dir_row.set_subtitle(tilde(cdir) + ("  (dùng chung với lệnh claude thường)" if mode == "shared" else ""))
        if mode == "shared":
            where = ("Profile này DÙNG CHUNG ~/.claude với lệnh `claude` thường: đăng nhập/đăng xuất ở đây là "
                     "đăng nhập/đăng xuất tài khoản Claude Code mặc định của máy.")
        else:
            where = (f"Đăng nhập, settings, MCP và lịch sử của Claude Code cho profile này nằm riêng trong\n{tilde(cdir)}\n"
                     "(biến CLAUDE_CONFIG_DIR). Lệnh `claude` thường và các profile khác không bị ảnh hưởng.")
        self.how_lbl.set_text(
            where + "\n\nĐăng nhập: bấm \"Đăng nhập…\", chọn loại tài khoản, trang đăng nhập mở trong trình duyệt "
            "(nên dùng cửa sổ riêng tư để chọn đúng tài khoản), cho phép xong là app tự nhận.\n\n"
            f"Sử dụng: nút \"Mở\" ở dưới, hoặc gõ `{cmd}` trong terminal (bật \"Lệnh terminal\"), hoặc dán "
            "lệnh export vào terminal đang mở.\n\nClaude Desktop có đăng nhập riêng (tab Tổng quan → "
            "Đăng nhập Claude Desktop); hai bên không dùng chung.")
        for r in self.env_rows:
            self.env_group.remove(r)
        self.env_rows = []
        env = cli.get("env") or {}
        if not env:
            r = Adw.ActionRow(title="Chưa có biến nào")
            r.add_css_class("dim-label")
            self.env_group.add(r)
            self.env_rows.append(r)
        for k, v in sorted(env.items()):
            secret = any(h in k.upper() for h in SECRET_HINTS)
            r = Adw.ActionRow(title=k, subtitle=("•" * 8) if secret and v else (v or "(rỗng)"))
            r.add_css_class("property")
            r.add_suffix(icon_button("document-edit-symbolic", "Sửa", lambda k=k, v=v: env_var_dialog(
                self.win, self.name, k, v, on_saved=self._load_cli)))
            r.add_suffix(icon_button("user-trash-symbolic", "Xóa", lambda k=k: self._del_env(k)))
            self.env_group.add(r)
            self.env_rows.append(r)

    def _del_env(self, key: str) -> None:
        meta = self.pm.store.get(self.name)
        env = dict(meta["cli"].get("env") or {})
        env.pop(key, None)
        self.pm.store.update(self.name, cli={"env": env})
        self.win.after_cli_meta_change(self.name)
        self._load_cli()

    def load_cli_status(self) -> None:
        if not self.name:
            return
        self._status_token += 1
        token = self._status_token
        name = self.name
        meta = self.pm.store.get(name)
        self.cli_spinner.set_visible(True)
        self.cli_status_row.set_title("Đang kiểm tra…")
        _set_status_icon(self.cli_status_icon, None)

        def work():
            binary = cli_auth.find_binary(self.pm.s)
            st = cli_auth.status(self.pm.s, name, meta, binary=binary)
            ver = cli_auth.binary_version(binary) if binary else ""
            return binary, ver, st

        def done(res) -> None:
            if token != self._status_token:
                return
            binary, ver, st = res
            self.cli_spinner.set_visible(False)
            ok, text = cli_auth.summarize_status(st)
            if ok:
                who = cli_auth.account_label(st)
                self.cli_status_row.set_title(f"Đã đăng nhập: {who}" if who else "Đã đăng nhập")
                self.cli_status_row.set_subtitle(_account_details(st))
            elif st.get("error"):
                self.cli_status_row.set_title("Không kiểm tra được")
                self.cli_status_row.set_subtitle(text)
            else:
                self.cli_status_row.set_title("Chưa đăng nhập")
                self.cli_status_row.set_subtitle("Bấm \"Đăng nhập…\" để gắn một tài khoản Claude cho profile này")
            _set_status_icon(self.cli_status_icon, ok)
            self.cli_login_btn.set_label("Đổi tài khoản…" if ok else "Đăng nhập…")
            for b, on in ((self.cli_login_btn, not ok), (self.open_cli_btn, ok)):
                (b.add_css_class if on else b.remove_css_class)("suggested-action")
            self.cli_logout_btn.set_visible(ok)
            self.cli_bin_row.set_subtitle(f"{binary}  ({ver})" if binary else "Không tìm thấy — đặt trong Cài đặt")
            self.win.set_cli_state(name, ok)

        def fail(e) -> None:
            if token == self._status_token:
                self.cli_spinner.set_visible(False)
                self.cli_status_row.set_title(f"Lỗi: {e}")
                _set_status_icon(self.cli_status_icon, False)

        run_async(work, done, fail)

    # -------------------------------------------------------------- public
    def set_profile(self, name: str) -> None:
        changed = name != self.name
        self.name = name
        self.profile = self.pm.get(name)
        self.update_view()
        self._load_desktop()
        self._load_cli()
        if changed:
            self.load_cli_status()
            self._load_size()

    def _load_size(self) -> None:
        name = self.name
        self.size_lbl.set_text("…")
        d = self.pm.data_dir(name)
        run_async(lambda: dir_size(d) if os.path.isdir(d) else 0,
                  lambda n: self.size_lbl.set_text(human_size(n)) if name == self.name else None)

    def update_view(self) -> None:
        p = self.profile
        if not p:
            return
        pids = self.win.running.get(p.name, [])
        running = bool(pids)
        self.launch_btn.set_visible(True)
        self.launch_btn.get_child().set_label("Hiện cửa sổ" if running else "Mở")
        self.stop_btn.set_visible(running)
        set_image(self.hero_img, p.icon_path)
        self.hero_name.set_text(p.display_name)
        self.hero_sub.set_text(p.name if p.display_name != p.name else p.data_dir)
        child = self.pills.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.pills.remove(child)
            child = nxt
        self.pills.append(pill(f"Đang chạy · {len(pids)} tiến trình", "success") if running else pill("Đã dừng"))
        if p.is_route_default:
            self.pills.append(pill("Nhận claude://"))
        cli_ok = self.win.cli_state.get(p.name)
        if cli_ok is True:
            self.pills.append(pill("CLI đã đăng nhập", "success"))
        elif cli_ok is False:
            self.pills.append(pill("CLI chưa đăng nhập", "warning"))

        route = self.win.route
        if p.is_route_default:
            self.route_row.set_subtitle("✔ Đang mở bằng profile này")
            self.route_btn.set_sensitive(False)
        else:
            label = {"popup": "popup chọn profile", "default": "Claude gốc", "": "chưa đặt"}.get(
                route, route.replace("other:", ""))
            self.route_row.set_subtitle(f"Đang mở bằng: {label}")
            self.route_btn.set_sensitive(True)

        self.data_row.set_subtitle(p.data_dir)
        _set_status_icon(self.data_status, p.has_data)
        self.menu_row.set_subtitle(p.app_desktop if p.has_app_desktop else "Chưa có")
        _set_status_icon(self.menu_status, p.has_app_desktop)
        self.shortcut_row.set_subtitle(p.user_desktop if p.has_user_desktop else "Không tạo")
        _set_status_icon(self.shortcut_status, p.has_user_desktop)
        self.icon_row.set_subtitle(p.icon_path if p.has_icon else "Chưa có")
        _set_status_icon(self.icon_status, p.has_icon)
        self.proc_row.set_subtitle(", ".join(map(str, pids)) if pids else "Không có")
        self.repair_banner.set_visible(not p.is_complete)
        self.rename_btn.set_sensitive(not running)
        self.rename_row.set_subtitle("Dừng profile trước khi đổi tên" if running
                                     else "Chuyển dữ liệu, icon, CLI và claude:// sang tên mới")
        self.created_row.set_subtitle(p.meta.get("created_at") or "Không rõ (tạo bằng script cũ)")
        self.note_row.set_subtitle(p.meta.get("note") or "—")


def Gio_menu(items: list[tuple[str, str] | None]) -> Gio.Menu:
    menu = Gio.Menu()
    section = Gio.Menu()
    for it in items:
        if it is None:
            menu.append_section(None, section)
            section = Gio.Menu()
            continue
        section.append(it[0], it[1])
    menu.append_section(None, section)
    return menu
