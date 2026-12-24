"""Các hộp thoại: tạo/clone profile, đổi tên, xóa, sao lưu/khôi phục, biến môi trường, cài đặt."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .. import archive, cli_auth, integration, processes, terminal
from ..profiles import normalize_name, validate_name
from .common import (confirm, error_dialog, hex_from_rgba, rgba_from_hex, run_async, string_combo,
                     text_button, toast)

if TYPE_CHECKING:
    from .window import MainWindow

SCOPE_LABELS = ["Chỉ cấu hình — MCP, tiện ích (không gồm đăng nhập)",
                "Toàn bộ — gồm phiên đăng nhập & lịch sử (bỏ cache)"]
SCOPE_VALUES = ["config", "full"]
CLI_MODE_LABELS = ["Riêng cho profile này (khuyên dùng)", "Dùng chung ~/.claude với lệnh claude thường",
                   "Thư mục tùy chọn"]
CLI_MODE_VALUES = ["isolated", "shared", "custom"]


# ---------------------------------------------------------------------------
class CreateProfileDialog(Adw.Dialog):
    """Tạo profile mới — trống, clone từ Claude gốc hoặc nhân bản profile có sẵn."""

    def __init__(self, win: "MainWindow", source: str = "") -> None:
        super().__init__(title="Nhân bản profile" if source else "Profile mới", content_width=620,
                         content_height=760)
        self.win = win
        self.pm = win.pm
        self.sources = ["", "default"] + self.pm.discover()

        tv = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Hủy")
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.create_btn = Gtk.Button(label="Tạo")
        self.create_btn.add_css_class("suggested-action")
        self.create_btn.connect("clicked", lambda *_: self._create())
        header.pack_end(self.create_btn)
        self.spinner = Adw.Spinner(visible=False)
        header.pack_end(self.spinner)
        tv.add_top_bar(header)

        page = Adw.PreferencesPage()
        tv.set_content(page)
        self.set_child(tv)

        # --- profile
        g = Adw.PreferencesGroup(title="Profile")
        self.name_row = Adw.EntryRow(title="Tên profile (a-z, 0-9, -, _)")
        self.name_row.connect("changed", lambda *_: self._validate())
        self.name_row.connect("entry-activated", lambda *_: self._create())
        g.add(self.name_row)
        self.display_row = Adw.EntryRow(title="Tên hiển thị (tùy chọn, vd: Công ty, Cá nhân)")
        g.add(self.display_row)
        self.color_auto = Adw.SwitchRow(title="Màu huy hiệu tự động", subtitle="Chọn màu chưa trùng với profile khác",
                                        active=True)
        g.add(self.color_auto)
        self.color_row = Adw.ActionRow(title="Màu huy hiệu")
        self.color_btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        self.color_btn.set_rgba(rgba_from_hex("#8b5cf6"))
        self.color_row.add_suffix(self.color_btn)
        self.color_row.set_activatable_widget(self.color_btn)
        self.color_auto.bind_property("active", self.color_row, "sensitive",
                                      GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.INVERT_BOOLEAN)
        g.add(self.color_row)
        self.shortcut_row = Adw.SwitchRow(title="Tạo shortcut ngoài Desktop",
                                          active=self.pm.s.desktop_shortcut_default)
        g.add(self.shortcut_row)
        page.add(g)
        self.name_group = g

        # --- nguồn
        g2 = Adw.PreferencesGroup(title="Dữ liệu ban đầu",
                                  description="Clone giúp profile mới có sẵn MCP/tiện ích hoặc cả phiên đăng nhập.")
        labels = ["Profile trống (đăng nhập mới)", f"Claude gốc ({self.pm.s.default_data_dir})"] + \
                 [f"Profile: {n}" for n in self.sources[2:]]
        self.source_row = string_combo("Khởi tạo từ", labels)
        self.source_row.connect("notify::selected", lambda *_: self._source_changed())
        g2.add(self.source_row)
        self.scope_row = string_combo("Phạm vi sao chép", SCOPE_LABELS)
        self.scope_row.connect("notify::selected", lambda *_: self._source_changed())
        g2.add(self.scope_row)
        self.copy_cli_row = Adw.SwitchRow(title="Sao chép cả cấu hình Claude Code CLI",
                                          subtitle="Settings, MCP, agents... của CLI profile nguồn")
        g2.add(self.copy_cli_row)
        self.source_warn = Gtk.Label(wrap=True, xalign=0, visible=False, margin_top=6)
        self.source_warn.add_css_class("status-warn")
        g2.add(self.source_warn)
        page.add(g2)

        # --- CLI
        g3 = Adw.PreferencesGroup(title="Claude Code CLI")
        self.cli_mode_row = string_combo("Thư mục cấu hình & đăng nhập", CLI_MODE_LABELS[:2])
        self.cli_mode_row.connect("notify::selected", lambda *_: self._source_changed())
        g3.add(self.cli_mode_row)
        self.wrapper_row = Adw.SwitchRow(title="Tạo lệnh terminal claude-<tên>",
                                         subtitle=f"Trong {self.pm.s.wrapper_dir}", active=True)
        g3.add(self.wrapper_row)
        self.seed_row = Adw.SwitchRow(title="Sao chép settings, CLAUDE.md, agents, MCP từ ~/.claude",
                                      subtitle="Không bao giờ sao chép thông tin đăng nhập", active=True)
        g3.add(self.seed_row)
        self.cli_login_row = Adw.SwitchRow(title="Đăng nhập CLI ngay sau khi tạo", active=False)
        g3.add(self.cli_login_row)
        page.add(g3)

        # --- sau khi tạo
        g4 = Adw.PreferencesGroup(title="Sau khi tạo")
        self.route_row = Adw.SwitchRow(title="Cho profile này nhận liên kết đăng nhập claude://",
                                       subtitle="Cần khi đăng nhập Claude Desktop lần đầu", active=True)
        g4.add(self.route_row)
        self.launch_row = Adw.SwitchRow(title="Mở Claude Desktop với profile mới", active=True)
        g4.add(self.launch_row)
        page.add(g4)

        if source:
            idx = self.sources.index(source) if source in self.sources else 0
            self.source_row.set_selected(idx)
            self.copy_cli_row.set_active(True)
            self.seed_row.set_active(False)
            self.name_row.set_text(self._suggest_name(source))
        self._source_changed()
        self._validate()
        GLib.idle_add(lambda: (self.name_row.grab_focus(), False)[1])

    def _suggest_name(self, source: str) -> str:
        existing = set(self.pm.discover())
        for i in range(2, 100):
            cand = f"{source}-{i}"[:32]
            if cand not in existing:
                return cand
        return ""

    @property
    def source(self) -> str:
        return self.sources[self.source_row.get_selected()]

    def _source_changed(self) -> None:
        src = self.source
        self.scope_row.set_visible(bool(src))
        self.copy_cli_row.set_visible(bool(src) and src != "default")
        isolated = self.cli_mode_row.get_selected() == 0
        self.seed_row.set_visible(isolated and not (self.copy_cli_row.get_visible() and self.copy_cli_row.get_active()))
        warn = ""
        if src:
            mode = SCOPE_VALUES[self.scope_row.get_selected()]
            src_dir = self.pm.source_dir(src)
            if mode == "full":
                warn = ("⚠ Clone toàn bộ sẽ sao chép phiên đăng nhập: profile mới dùng CHUNG tài khoản với nguồn. "
                        "Dùng khi muốn sao lưu/nhân bản cùng tài khoản.")
                if processes.find_pids(src_dir):
                    warn += "\n⚠ Profile nguồn đang chạy — nên dừng trước để dữ liệu nhất quán."
        self.source_warn.set_text(warn)
        self.source_warn.set_visible(bool(warn))

    def _validate(self) -> bool:
        name = normalize_name(self.name_row.get_text())
        err = validate_name(name) if name else None
        if not err and name and self.pm.exists(name):
            err = f"Profile '{name}' đã tồn tại."
        if err:
            self.name_row.add_css_class("error")
            self.name_group.set_description(err)
        else:
            self.name_row.remove_css_class("error")
            self.name_group.set_description(
                f"Dữ liệu: {self.pm.data_dir(name)}" if name else "Mỗi profile là một phiên Claude Desktop độc lập.")
        ok = bool(name) and not err
        self.create_btn.set_sensitive(ok)
        return ok

    def _create(self) -> None:
        if not self._validate() or not self.create_btn.get_sensitive():
            return
        name = normalize_name(self.name_row.get_text())
        src = self.source
        mode = SCOPE_VALUES[self.scope_row.get_selected()] if src else "empty"
        params = dict(
            display_name=self.display_row.get_text().strip(),
            color="" if self.color_auto.get_active() else hex_from_rgba(self.color_btn.get_rgba()),
            desktop_shortcut=self.shortcut_row.get_active(),
        )
        cli_mode = CLI_MODE_VALUES[self.cli_mode_row.get_selected()]
        copy_cli = self.copy_cli_row.get_visible() and self.copy_cli_row.get_active()
        seed = self.seed_row.get_visible() and self.seed_row.get_active() and cli_mode == "isolated"
        wrapper = self.wrapper_row.get_active()
        route = self.route_row.get_active()
        launch = self.launch_row.get_active()
        cli_login = self.cli_login_row.get_active()
        pm = self.pm
        logs: list[str] = []

        def progress(rel: str) -> None:
            GLib.idle_add(lambda: (self.name_group.set_description(f"Đang sao chép: {rel}"), False)[1])

        def work() -> list[str]:
            if src and src != "default":
                pm.duplicate(src, name, clone_mode=mode, copy_cli=copy_cli, log=logs.append, progress=progress)
                pm.update_meta(name, regenerate=True, desktop_shortcut=params["desktop_shortcut"], log=logs.append,
                               display_name=params["display_name"], color=params["color"])
            else:
                pm.create(name, clone_from=src, clone_mode=mode, log=logs.append, progress=progress, **params)
            pm.store.update(name, cli={"mode": cli_mode})
            meta = pm.store.get(name)
            if seed:
                logs.extend(cli_auth.seed_config(pm.s, name, meta, list(cli_auth.SEEDABLE)))
            if wrapper:
                try:
                    logs.append("Lệnh CLI: " + cli_auth.write_wrapper(pm.s, name, meta))
                    pm.store.update(name, cli={"wrapper": True})
                except (FileExistsError, OSError) as e:
                    logs.append(f"Không tạo được lệnh CLI: {e}")
            if route:
                pm.set_route(name)
                logs.append("claude:// → " + name)
            return logs

        def done(lines: list[str]) -> None:
            for ln in lines:
                self.win.log(f"[{name}] {ln}")
            self._busy(False)  # can_close=False khi bận → phải mở lại trước khi close()
            self.close()
            self.win.refresh(select=name)
            toast(self.win, f"Đã tạo profile '{name}'")
            if launch:
                self.win.launch(name)
            if cli_login:
                self.win.cli_login(name)

        def fail(e: Exception) -> None:
            self._busy(False)
            error_dialog(self, "Không tạo được profile", e)
            self.win.refresh()

        self._busy(True)
        run_async(work, done, fail)

    def _busy(self, busy: bool) -> None:
        self.spinner.set_visible(busy)
        self.create_btn.set_sensitive(not busy)
        self.set_can_close(not busy)


# ---------------------------------------------------------------------------
def rename_dialog(win: "MainWindow", name: str) -> None:
    entry = Adw.EntryRow(title="Tên mới")
    entry.set_text(name)
    box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    box.add_css_class("boxed-list")
    box.append(entry)

    def do() -> None:
        new = normalize_name(entry.get_text())

        def work():
            return win.pm.rename(name, new, log=lambda m: win.log(f"[{name}→{new}] {m}"))

        run_async(work, lambda p: (win.refresh(select=p.name), toast(win, f"Đã đổi tên thành '{p.name}'")),
                  lambda e: error_dialog(win, "Không đổi tên được", e))

    confirm(win, f"Đổi tên profile '{name}'",
            "Thư mục dữ liệu, icon, shortcut, cấu hình CLI và định tuyến claude:// sẽ được chuyển theo tên mới. "
            "Profile phải đang dừng.", "Đổi tên", do, extra=box)


# ---------------------------------------------------------------------------
def remove_dialog(win: "MainWindow", name: str) -> None:
    pm = win.pm
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    opts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    opts.add_css_class("boxed-list")
    keep = Adw.SwitchRow(title="Giữ lại dữ liệu",
                         subtitle=f"Chuyển dữ liệu vào {pm.removed_root()}/ thay vì xóa hẳn")
    rm_cli = Adw.SwitchRow(title="Xóa cả cấu hình & đăng nhập CLI",
                           subtitle=cli_auth.effective_config_dir(pm.s, name, pm.store.get(name)))
    opts.append(keep)
    opts.append(rm_cli)
    plan_lbl = Gtk.Label(xalign=0, wrap=True, selectable=True)
    plan_lbl.add_css_class("caption")
    box.append(opts)
    box.append(plan_lbl)

    def update(*_a) -> None:
        lines = pm.removal_plan(name, keep_data=keep.get_active(), remove_cli=rm_cli.get_active())
        plan_lbl.set_text("\n".join("• " + x for x in lines) or "Không có gì để xóa.")

    keep.connect("notify::active", update)
    rm_cli.connect("notify::active", update)
    rm_cli.set_visible(pm.store.get(name)["cli"].get("mode") == "isolated")
    update()

    def do() -> None:
        k, c = keep.get_active(), rm_cli.get_active()

        def work():
            return pm.remove(name, keep_data=k, remove_cli=c, log=lambda m: win.log(f"[{name}] {m}"))

        run_async(work, lambda _r: (win.refresh(select=None), toast(win, f"Đã xóa profile '{name}'")),
                  lambda e: error_dialog(win, "Không xóa được", e))

    confirm(win, f"Xóa profile '{name}'?",
            "Các tiến trình Claude của profile sẽ bị dừng. Nếu không bật \"Giữ lại dữ liệu\", "
            "dữ liệu bị xóa vĩnh viễn.", "Xóa", do,
            destructive=True, extra=box)


# ---------------------------------------------------------------------------
def export_dialog(win: "MainWindow", name: str) -> None:
    fd = Gtk.FileDialog(title=f"Sao lưu profile {name}", initial_name=f"claude-profile-{name}.tar.gz")

    def picked(dlg, res) -> None:
        try:
            f = dlg.save_finish(res)
        except GLib.Error:
            return
        if not f:
            return
        dest = f.get_path()
        opts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        opts.add_css_class("boxed-list")
        data = Adw.SwitchRow(title="Dữ liệu Claude Desktop", subtitle="Bỏ qua cache", active=True)
        cli = Adw.SwitchRow(title="Cấu hình Claude Code CLI", active=True)
        cred = Adw.SwitchRow(title="Kèm thông tin đăng nhập CLI",
                             subtitle="⚠ File sao lưu sẽ chứa token — giữ bí mật", active=False)
        for r in (data, cli, cred):
            opts.append(r)

        def do() -> None:
            win.log(f"[{name}] Đang sao lưu → {dest}")
            run_async(lambda: archive.export_profile(win.pm, name, dest, include_data=data.get_active(),
                                                     include_cli=cli.get_active(),
                                                     include_credentials=cred.get_active()),
                      lambda p: (win.log(f"[{name}] Đã sao lưu: {p}"), toast(win, "Đã sao lưu profile")),
                      lambda e: error_dialog(win, "Sao lưu thất bại", e))
            toast(win, "Đang sao lưu… (có thể mất vài phút)")

        confirm(win, "Tùy chọn sao lưu", dest, "Sao lưu", do, extra=opts)

    fd.save(win, None, picked)


def import_dialog(win: "MainWindow") -> None:
    fd = Gtk.FileDialog(title="Khôi phục profile từ file sao lưu")
    flt = Gtk.FileFilter(name="Sao lưu profile (*.tar.gz)")
    flt.add_pattern("*.tar.gz")
    store = Gio_ListStore_of(flt)
    fd.set_filters(store)

    def picked(dlg, res) -> None:
        try:
            f = dlg.open_finish(res)
        except GLib.Error:
            return
        path = f.get_path()
        try:
            manifest = archive.read_manifest(path)
        except Exception as e:  # noqa: BLE001
            error_dialog(win, "File sao lưu không hợp lệ", e)
            return
        entry = Adw.EntryRow(title="Tên profile mới")
        orig = manifest.get("name", "")
        entry.set_text(orig if not win.pm.exists(orig) else f"{orig}-restored")
        lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lb.add_css_class("boxed-list")
        lb.append(entry)
        parts = []
        if manifest.get("has_data"):
            parts.append("dữ liệu Desktop")
        if manifest.get("has_cli"):
            parts.append("cấu hình CLI" + (" + đăng nhập" if manifest.get("credentials") else ""))

        def do() -> None:
            new = normalize_name(entry.get_text())
            run_async(lambda: archive.import_profile(win.pm, path, new,
                                                     desktop_shortcut=win.pm.s.desktop_shortcut_default),
                      lambda n: (win.log(f"[{n}] Đã khôi phục từ {path}"), win.refresh(select=n),
                                 toast(win, f"Đã khôi phục profile '{n}'")),
                      lambda e: error_dialog(win, "Khôi phục thất bại", e))

        confirm(win, f"Khôi phục profile '{orig}'", "Gồm: " + (", ".join(parts) or "chỉ metadata"),
                "Khôi phục", do, extra=lb)

    fd.open(win, None, picked)


def Gio_ListStore_of(*filters: Gtk.FileFilter) -> Gio.ListStore:
    store = Gio.ListStore.new(Gtk.FileFilter)
    for f in filters:
        store.append(f)
    return store


# ---------------------------------------------------------------------------
def env_var_dialog(win: "MainWindow", name: str, key: str = "", value: str = "",
                   on_saved: Callable[[], None] | None = None) -> None:
    lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    lb.add_css_class("boxed-list")
    k = Adw.EntryRow(title="Tên biến (vd: ANTHROPIC_MODEL)")
    k.set_text(key)
    v = Adw.PasswordEntryRow(title="Giá trị") if any(
        s in key.upper() for s in ("KEY", "TOKEN", "SECRET")) else Adw.EntryRow(title="Giá trị")
    v.set_text(value)
    lb.append(k)
    lb.append(v)

    def do() -> None:
        kk = k.get_text().strip()
        if not kk or not kk.replace("_", "").isalnum() or kk[0].isdigit():
            error_dialog(win, "Tên biến không hợp lệ", "Chỉ dùng chữ, số và '_' (không bắt đầu bằng số).")
            return
        meta = win.pm.store.get(name)
        env = dict(meta["cli"].get("env") or {})
        if key and key != kk:
            env.pop(key, None)
        env[kk] = v.get_text()
        win.pm.store.update(name, cli={"env": env})
        win.after_cli_meta_change(name)
        if on_saved:
            on_saved()

    confirm(win, "Biến môi trường CLI" if not key else f"Sửa {key}",
            "Áp dụng khi chạy Claude Code CLI của profile (terminal trong app và lệnh claude-<tên>).",
            "Lưu", do, extra=lb)


def seed_dialog(win: "MainWindow", name: str) -> None:
    lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    lb.add_css_class("boxed-list")
    rows = {}
    for key, label in cli_auth.SEEDABLE.items():
        r = Adw.SwitchRow(title=label, active=key in ("settings.json", "CLAUDE.md", "mcp"))
        rows[key] = r
        lb.append(r)
    overwrite = Adw.SwitchRow(title="Ghi đè nếu đã có", active=False)
    lb.append(overwrite)

    def do() -> None:
        items = [k for k, r in rows.items() if r.get_active()]
        try:
            out = cli_auth.seed_config(win.pm.s, name, win.pm.store.get(name), items,
                                       overwrite=overwrite.get_active())
        except (OSError, ValueError) as e:
            error_dialog(win, "Không sao chép được", e)
            return
        for ln in out:
            win.log(f"[{name}] {ln}")
        toast(win, "; ".join(out)[:120] or "Không có gì để sao chép")

    confirm(win, "Sao chép cấu hình từ ~/.claude",
            "Thông tin đăng nhập (.credentials.json) không bao giờ được sao chép.", "Sao chép", do, extra=lb)


# ---------------------------------------------------------------------------
PATH_FIELDS = [
    ("dummy_root", "Thư mục dữ liệu profile Desktop"),
    ("cli_root", "Thư mục gốc cấu hình CLI"),
    ("default_data_dir", "Dữ liệu Claude gốc"),
    ("app_dir", "Thư mục App Menu (.desktop)"),
    ("desktop_dir", "Thư mục Desktop"),
    ("icon_dir", "Thư mục icon 256x256"),
    ("mimeapps", "File mimeapps.list"),
    ("claude_desktop_bin", "Chương trình Claude Desktop"),
    ("launcher", "Script launcher"),
    ("appid_so", "Thư viện app-id (LD_PRELOAD)"),
    ("base_icon", "Icon gốc (trống = tự dò)"),
    ("font_path", "Font chữ huy hiệu"),
    ("cli_binary", "Claude Code CLI (trống = tự dò)"),
    ("wrapper_dir", "Thư mục lệnh claude-<tên>"),
]


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, win: "MainWindow") -> None:
        super().__init__(title="Cài đặt", search_enabled=True)
        self.win = win
        s = win.pm.s

        # --- chung
        p1 = Adw.PreferencesPage(title="Chung", icon_name="preferences-system-symbolic")
        g = Adw.PreferencesGroup(title="Hành vi")
        notif = Adw.SwitchRow(title="Thông báo hệ thống", active=s.notifications)
        notif.connect("notify::active", lambda r, _p: self._set("notifications", r.get_active()))
        g.add(notif)
        sc = Adw.SwitchRow(title="Mặc định tạo shortcut ngoài Desktop", active=s.desktop_shortcut_default)
        sc.connect("notify::active", lambda r, _p: self._set("desktop_shortcut_default", r.get_active()))
        g.add(sc)
        spin = Adw.SpinRow.new_with_range(1, 60, 1)
        spin.set_title("Chu kỳ cập nhật trạng thái (giây)")
        spin.set_value(s.auto_refresh_seconds)
        spin.connect("notify::value", lambda r, _p: self._set("auto_refresh_seconds", int(r.get_value()),
                                                               refresh_timer=True))
        g.add(spin)
        terms = [""] + terminal.available()
        labels = ["Terminal nhúng trong app"] + terms[1:]
        tr = string_combo("Mở phiên Claude Code bằng", labels, "Đăng nhập/đăng xuất luôn dùng terminal nhúng")
        tr.set_selected(terms.index(s.terminal) if s.terminal in terms else 0)
        tr.connect("notify::selected", lambda r, _p: self._set("terminal", terms[r.get_selected()]))
        g.add(tr)
        p1.add(g)
        self.add(p1)

        # --- đường dẫn
        p2 = Adw.PreferencesPage(title="Đường dẫn", icon_name="folder-symbolic")
        g2 = Adw.PreferencesGroup(title="Đường dẫn",
                                  description="Mặc định khớp với các script cũ. Nhấn ✓ để áp dụng từng dòng.")
        found = cli_auth.find_binary(s) or "không tìm thấy"
        for key, title in PATH_FIELDS:
            row = Adw.EntryRow(title=title, show_apply_button=True)
            row.set_text(getattr(s, key))
            if key == "cli_binary":
                row.set_tooltip_text(f"Đang dùng: {found}")
            if key == "base_icon":
                row.set_tooltip_text(f"Đang dùng: {s.resolved_base_icon or 'không tìm thấy'}")
            row.connect("apply", lambda r, k=key: self._set(k, r.get_text().strip(), refresh=True))
            g2.add(row)
        p2.add(g2)
        self.add(p2)

        # --- tích hợp
        p3 = Adw.PreferencesPage(title="Tích hợp", icon_name="application-x-addon-symbolic")
        g3 = Adw.PreferencesGroup(title="Tích hợp hệ thống",
                                  description="Lệnh claude-profile-manager, mục App Menu và popup chọn profile "
                                              "khi đăng nhập claude://.")
        self.int_rows: dict[str, Adw.ActionRow] = {}
        for key, title in (("command", "Lệnh claude-profile-manager"), ("menu", "Mục trong App Menu"),
                           ("dispatcher", "Popup chọn profile (claude://)"), ("launcher", "Script launcher")):
            r = Adw.ActionRow(title=title)
            self.int_rows[key] = r
            g3.add(r)
        btns = Gtk.Box(spacing=8, margin_top=12, halign=Gtk.Align.END)
        btns.append(text_button("Gỡ tích hợp", self._uninstall, css="destructive-action"))
        btns.append(text_button("Cài lại launcher", self._launcher))
        btns.append(text_button("Cài đặt / cập nhật", self._install, css="suggested-action"))
        g3.add(btns)
        p3.add(g3)
        self.add(p3)
        self._update_integration()

    def _set(self, key: str, value, refresh: bool = False, refresh_timer: bool = False) -> None:
        setattr(self.win.pm.s, key, value)
        self.win.pm.s.save()
        if refresh:
            self.win.refresh()
        if refresh_timer:
            self.win.restart_timer()

    def _update_integration(self) -> None:
        st = integration.status(self.win.pm.s)
        for k, r in self.int_rows.items():
            r.set_subtitle("✔ Đã cài" if st[k] else "✘ Chưa cài")

    def _install(self) -> None:
        try:
            self.win.pm.ensure_launcher()
            for ln in integration.install(self.win.pm.s):
                self.win.log(ln)
            self.add_toast(Adw.Toast.new("Đã cài đặt tích hợp"))
        except OSError as e:
            error_dialog(self, "Lỗi", e)
        self._update_integration()
        self.win.refresh()

    def _uninstall(self) -> None:
        for ln in integration.uninstall(self.win.pm.s):
            self.win.log(ln)
        self.add_toast(Adw.Toast.new("Đã gỡ tích hợp"))
        self._update_integration()
        self.win.refresh()

    def _launcher(self) -> None:
        self.win.pm.ensure_launcher(force=True)
        self.add_toast(Adw.Toast.new("Đã ghi lại launcher"))
        self._update_integration()


def cli_mode_index(meta: dict) -> int:
    mode = (meta.get("cli") or {}).get("mode", "isolated")
    return CLI_MODE_VALUES.index(mode) if mode in CLI_MODE_VALUES else 0

