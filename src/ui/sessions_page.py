"""Trang Sessions: xem, chép (menu / kéo-thả lên profile ở thanh bên) và đồng bộ session giữa các profile."""
from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import sessions
from ..sessions import CLI, DEFAULT, DESKTOP, Session
from ..util import human_size
from .common import confirm, error_dialog, icon_button, pill, profile_image, run_async, text_button, tilde

if TYPE_CHECKING:
    from .window import MainWindow

KIND_FILTERS = ("all", DESKTOP, CLI)


def relative_time(ts: float) -> str:
    if not ts:
        return ""
    d = time.time() - ts
    if d < 60:
        return "vừa xong"
    if d < 3600:
        return f"{int(d // 60)} phút trước"
    if d < 86400:
        return f"{int(d // 3600)} giờ trước"
    if d < 2 * 86400:
        return "hôm qua"
    if d < 30 * 86400:
        return f"{int(d // 86400)} ngày trước"
    return time.strftime("%d/%m/%Y", time.localtime(ts))


class SessionsPage(Gtk.Box):
    def __init__(self, win: "MainWindow") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.pm = win.pm
        self.all: list[Session] = []
        self.by_key: dict[str, Session] = {}
        self.have: dict[str, set[str]] = {}  # key_str → profile đã có họ session
        self._token = 0
        self._filter_profiles: list[str | None] = [None]
        self._loading_filter = False
        self._busy_count = 0

        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Sessions", subtitle="Tab Code (Desktop) & Claude Code CLI"))
        header.pack_start(icon_button("view-refresh-symbolic", "Làm mới", self.reload))
        self.sync_btn = text_button("Đồng bộ tất cả…", self.open_sync, css="suggested-action",
                                    icon="mail-send-receive-symbolic")
        self.sync_btn.set_tooltip_text("Chép mọi session còn thiếu sang mọi profile (Ctrl+Shift+S)")
        header.pack_end(self.sync_btn)
        tv.add_top_bar(header)

        # thanh lọc
        bar = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        self.search = Gtk.SearchEntry(placeholder_text="Tìm theo tiêu đề, thư mục…", hexpand=True)
        self.search.connect("search-changed", lambda *_: self._render())
        bar.append(self.search)
        self.profile_dd = Gtk.DropDown.new_from_strings(["Mọi profile"])
        self.profile_dd.set_tooltip_text("Lọc theo profile")
        self.profile_dd.connect("notify::selected", self._on_filter_changed)
        bar.append(self.profile_dd)
        self.kind_group = Adw.ToggleGroup()
        for name, label in (("all", "Tất cả"), (DESKTOP, "Tab Code"), (CLI, "CLI")):
            self.kind_group.add(Adw.Toggle(name=name, label=label))
        self.kind_group.set_active_name("all")
        self.kind_group.connect("notify::active-name", self._on_filter_changed)
        bar.append(self.kind_group)
        self.archived_btn = Gtk.ToggleButton(icon_name="folder-symbolic", tooltip_text="Hiện session đã lưu trữ")
        self.archived_btn.connect("toggled", self._on_filter_changed)
        bar.append(self.archived_btn)
        tv.add_top_bar(bar)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(Adw.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                         width_request=32, height_request=32), "loading")
        self.empty = Adw.StatusPage(icon_name="document-open-recent-symbolic", title="Chưa có session nào",
                                    description="Session tab Code của Claude Desktop và Claude Code CLI ở mọi "
                                                "profile sẽ hiện ở đây.")
        self.stack.add_named(self.empty, "empty")
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                                margin_start=12, margin_end=12)
        hint = Gtk.Label(xalign=0, wrap=True,
                         label="Kéo một session thả vào profile ở thanh bên (hoặc dùng nút sao chép) để mang nó "
                               "sang profile đó. Bản sao độc lập: chat tiếp ở hai nơi không ảnh hưởng nhau.")
        hint.add_css_class("dim-label")
        self.hint = hint
        clamp = Adw.Clamp(maximum_size=920, child=self.list_box)
        self.stack.add_named(Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp),
                             "list")
        tv.set_content(self.stack)
        tv.set_vexpand(True)
        self.append(tv)

        group = Gio.SimpleActionGroup()
        act = Gio.SimpleAction.new("copy", GLib.VariantType.new("s"))
        act.connect("activate", self._on_copy_action)
        group.add_action(act)
        self.insert_action_group("sess", group)

    # ------------------------------------------------------------- nhãn
    def label(self, profile: str) -> str:
        if profile == DEFAULT:
            return "Claude gốc"
        return self.pm.store.get(profile).get("display_name") or profile

    def icon(self, profile: str) -> str:
        return self.pm.s.resolved_base_icon if profile == DEFAULT else self.pm.icon_path(profile)

    def targets(self, s: Session) -> list[str]:
        if s.kind == DESKTOP:
            return [p for p in sessions.desktop_profiles(self.pm) if p != s.profile]
        return [p for p in sessions.cli_locations(self.pm) if p != s.profile]

    def lookup(self, key_str: str) -> Session | None:
        return self.by_key.get(key_str)

    # ------------------------------------------------------------- nạp
    def reload(self) -> None:
        self._token += 1
        token = self._token
        if not self.all:
            self.stack.set_visible_child_name("loading")
        pm = self.pm

        def work():
            found = sessions.list_sessions(pm)
            ledger = sessions.Ledger()
            have: dict[str, set[str]] = {}
            for kind in sessions.KINDS:
                fam = sessions.Families(kind, found, ledger)
                for s in found:
                    if s.kind == kind:
                        have[s.key_str] = fam.profiles_having(s)
            return found, have

        def done(res) -> None:
            if token != self._token:
                return
            self.all, self.have = res
            self.by_key = {s.key_str: s for s in self.all}
            self._update_profile_filter()
            self._render()

        def failed(e: Exception) -> None:
            if token == self._token:
                self.stack.set_visible_child_name("empty")
                error_dialog(self.win, "Không đọc được danh sách session", e)

        run_async(work, done, failed)

    def _update_profile_filter(self) -> None:
        profiles: list[str] = []
        for s in self.all:
            if s.profile not in profiles:
                profiles.append(s.profile)
        profiles.sort(key=lambda p: (p != DEFAULT, p))
        keys: list[str | None] = [None, *profiles]
        if keys == self._filter_profiles:
            return
        cur = self._filter_profiles[self.profile_dd.get_selected()] if self._filter_profiles else None
        self._loading_filter = True
        try:
            self._filter_profiles = keys
            self.profile_dd.set_model(Gtk.StringList.new(["Mọi profile", *[self.label(p) for p in profiles]]))
            self.profile_dd.set_selected(keys.index(cur) if cur in keys else 0)
        finally:
            self._loading_filter = False

    def _on_filter_changed(self, *_a) -> None:
        if not self._loading_filter:
            GLib.idle_add(lambda: (self._render(), False)[1])  # không dựng lại UI ngay trong tín hiệu của widget

    def _visible(self) -> list[Session]:
        q = self.search.get_text().strip().lower()
        idx = self.profile_dd.get_selected()
        prof = self._filter_profiles[idx] if 0 <= idx < len(self._filter_profiles) else None
        kind = self.kind_group.get_active_name() or "all"
        show_archived = self.archived_btn.get_active()
        out = []
        for s in self.all:
            if prof and s.profile != prof:
                continue
            if kind != "all" and s.kind != kind:
                continue
            if s.archived and not show_archived:
                continue
            if q and q not in s.title.lower() and q not in s.cwd.lower() and q not in self.label(s.profile).lower():
                continue
            out.append(s)
        return out

    # ------------------------------------------------------------- hiển thị
    def _render(self) -> None:
        child = self.list_box.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.list_box.remove(child)
            child = nxt
        vis = self._visible()
        if not vis:
            self.empty.set_title("Không có session phù hợp" if self.all else "Chưa có session nào")
            self.stack.set_visible_child_name("empty")
            return
        self.list_box.append(self.hint)
        groups: dict[str, list[Session]] = {}
        for s in vis:  # đã sắp theo thời gian → nhóm mới nhất đứng trước
            groups.setdefault(s.cwd, []).append(s)
        for cwd, items in groups.items():
            g = Adw.PreferencesGroup(title=GLib.markup_escape_text(os.path.basename(cwd.rstrip("/")) or "(không rõ thư mục)"),
                                     description=GLib.markup_escape_text(tilde(cwd)) if cwd else None)
            for s in items:
                g.add(self._row(s))
            self.list_box.append(g)
        self.stack.set_visible_child_name("list")

    def _row(self, s: Session) -> Adw.ActionRow:
        row = Adw.ActionRow(title=s.title, use_markup=False, title_lines=1, subtitle_lines=2)
        row.set_tooltip_text(s.title)
        bits = [self.label(s.profile), sessions.KIND_LABELS[s.kind], relative_time(s.updated), human_size(s.size)]
        if s.archived:
            bits.append("đã lưu trữ")
        others = sorted(self.have.get(s.key_str, set()) - {s.profile}, key=lambda p: (p != DEFAULT, p))
        if others:
            bits.append("cũng có ở: " + ", ".join(self.label(p) for p in others))
        row.set_subtitle(" · ".join(b for b in bits if b))
        row.add_prefix(profile_image(self.icon(s.profile), 32))
        if not s.can_copy:
            row.add_suffix(pill("thiếu transcript", "warning"))
            return row
        if s.kind == CLI:
            row.add_suffix(icon_button("utilities-terminal-symbolic", "Tiếp tục trong terminal",
                                       lambda s=s: self.resume_cli(s)))
        row.add_suffix(self._copy_menu(s))
        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        drag.connect("prepare", lambda _src, _x, _y, s=s: Gdk.ContentProvider.new_for_value(s.key_str))
        drag.connect("drag-begin", lambda src, _d, s=s, row=row: self._drag_begin(src, row, s))
        drag.connect("drag-end", lambda *_a: self.win.set_drop_mode(None))
        row.add_controller(drag)
        return row

    def _copy_menu(self, s: Session) -> Gtk.MenuButton:
        menu = Gio.Menu()
        have = self.have.get(s.key_str, set())
        for p in self.targets(s):
            label = self.label(p) + ("  (đã có)" if p in have else "")
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("sess.copy", GLib.Variant.new_string(f"{s.key_str}\n{p}"))
            menu.append_item(item)
        btn = Gtk.MenuButton(icon_name="edit-copy-symbolic", menu_model=menu, valign=Gtk.Align.CENTER,
                             tooltip_text="Sao chép sang profile…")
        btn.add_css_class("flat")
        if not menu.get_n_items():
            btn.set_sensitive(False)
            btn.set_tooltip_text("Không có profile đích nào khác")
        return btn

    def _drag_begin(self, src: Gtk.DragSource, row: Gtk.Widget, s: Session) -> None:
        src.set_icon(Gtk.WidgetPaintable.new(row), 24, 16)
        self.win.set_drop_mode(s)

    def _on_copy_action(self, _a, param: GLib.Variant) -> None:
        key, _, dst = param.get_string().rpartition("\n")
        s = self.lookup(key)
        if s:
            self.copy(s, dst)

    # ------------------------------------------------------------- chép
    def copy(self, s: Session, dst: str) -> None:
        if s.kind == CLI:
            dst = sessions.cli_owner(self.pm, dst)
        if dst == s.profile:
            self.win.toast_overlay.add_toast(Adw.Toast(title=f"Session đã ở {self.label(dst)}"))
            return
        if dst not in self.targets(s):
            why = "chưa dùng Claude Code CLI" if s.kind == CLI else "không có Claude Desktop"
            self.win.toast_overlay.add_toast(Adw.Toast(title=f"Không chép được: {self.label(dst)} {why}"))
            return
        if not s.can_copy:
            error_dialog(self.win, "Không chép được", "Không tìm thấy transcript của session này.")
            return
        if dst in self.have.get(s.key_str, set()):
            confirm(self.win, f"{self.label(dst)} đã có session này",
                    "Profile này đã có bản gốc hoặc bản sao của session. Chép thêm một bản độc lập nữa?",
                    "Chép thêm", lambda: self._check_running(s, dst))
        else:
            self._check_running(s, dst)

    def _check_running(self, s: Session, dst: str) -> None:
        if s.kind != DESKTOP or not sessions.is_running(self.pm, dst):
            self._do_copy(s, dst)
            return
        d = Adw.AlertDialog(heading=f"Claude ({self.label(dst)}) đang mở",
                            body="Claude Desktop chỉ thấy session mới sau khi mở lại. Dừng profile này, chép rồi "
                                 "tự mở lại?")
        d.add_response("cancel", "Hủy")
        d.add_response("later", "Chép, mở lại sau")
        d.add_response("stop", "Dừng & chép")
        d.set_response_appearance("stop", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("stop")
        d.set_close_response("cancel")

        def resp(_d, r: str) -> None:
            if r == "stop":
                self._do_copy(s, dst, restart=True)
            elif r == "later":
                self._do_copy(s, dst, allow_running=True)

        d.connect("response", resp)
        d.present(self.win)

    def _do_copy(self, s: Session, dst: str, restart: bool = False, allow_running: bool = False) -> None:
        pm = self.pm
        label = self.label(dst)
        self._busy(True)
        pending = Adw.Toast(title=f"Đang chép “{s.title[:40]}” sang {label}…", timeout=0)
        self.win.toast_overlay.add_toast(pending)

        def work() -> Session:
            if restart:
                sessions.stop_profile(pm, dst)
            out = sessions.copy_session(pm, s, dst, ledger=sessions.Ledger(), allow_running=allow_running or restart)
            if restart:
                pm.launch(dst)
            return out

        def done(out: Session) -> None:
            pending.dismiss()
            self._busy(False)
            self.win.log(f"[{dst}] Đã chép session “{out.title}” từ {self.label(s.profile)}")
            if out.kind == CLI:
                t = Adw.Toast(title=f"Đã chép sang {label}", button_label="Tiếp tục", timeout=6)
                t.connect("button-clicked", lambda *_: self.resume_cli(out))
            elif restart:
                t = Adw.Toast(title=f"Đã chép và mở lại Claude ({label})", timeout=5)
            elif allow_running:
                t = Adw.Toast(title=f"Đã chép — mở lại Claude ({label}) để thấy session", button_label="Mở lại",
                              timeout=8)
                t.connect("button-clicked", lambda *_: self.restart_profile(dst))
            else:
                t = Adw.Toast(title=f"Đã chép sang {label}", button_label="Mở", timeout=6)
                t.connect("button-clicked", lambda *_: self.win.launch(dst))
            self.win.toast_overlay.add_toast(t)
            self.win._tick()
            self.reload()

        def failed(e: Exception) -> None:
            pending.dismiss()
            self._busy(False)
            error_dialog(self.win, "Không chép được session", e)
            self.reload()

        run_async(work, done, failed)

    def restart_profile(self, profile: str) -> None:
        pm = self.pm
        run_async(lambda: (sessions.stop_profile(pm, profile), pm.launch(profile)),
                  lambda _r: (self.win.toast_overlay.add_toast(Adw.Toast(title=f"Đã mở lại Claude ({self.label(profile)})")),
                              self.win._tick()),
                  lambda e: error_dialog(self.win, "Không mở lại được", e))

    def _busy(self, on: bool) -> None:
        self._busy_count = max(0, self._busy_count + (1 if on else -1))
        self.sync_btn.set_sensitive(self._busy_count == 0)

    # ------------------------------------------------------------- khác
    def resume_cli(self, s: Session) -> None:
        cwd = s.cwd if s.cwd and os.path.isdir(s.cwd) else os.path.expanduser("~")
        self.win.open_cli(s.profile, args=["--resume", s.id], cwd=cwd, title=s.title)

    def open_sync(self) -> None:
        from .sync_dialog import SyncDialog
        SyncDialog(self.win, on_done=self.reload).present(self.win)


def cli_meta(pm, profile: str) -> dict:
    """Metadata CLI cho profile; 'default' = Claude Code dùng ~/.claude (không đặt CLAUDE_CONFIG_DIR)."""
    meta = pm.store.get(profile)
    if profile == DEFAULT:
        meta["cli"] = dict(meta.get("cli") or {}, mode="shared", env={})
    return meta

