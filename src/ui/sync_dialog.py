"""Dialog "Đồng bộ tất cả": chọn profile / loại session, xem trước rồi chép mọi session còn thiếu."""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, GLib, Gtk

from .. import sessions
from ..sessions import CLI, DEFAULT, DESKTOP, SyncPlan
from ..util import human_size
from .common import error_dialog, run_async

if TYPE_CHECKING:
    from .window import MainWindow

PREVIEW_LIMIT = 40


class SyncDialog(Adw.Dialog):
    def __init__(self, win: "MainWindow", on_done: Callable[[], None] | None = None) -> None:
        super().__init__(title="Đồng bộ tất cả session", content_width=560, content_height=720)
        self.win = win
        self.pm = win.pm
        self.on_done = on_done
        self.plan: SyncPlan | None = None
        self._token = 0
        self._running = False
        self._cancel = threading.Event()

        tv = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        self.cancel_btn = Gtk.Button(label="Hủy")
        self.cancel_btn.connect("clicked", lambda *_: self._on_cancel())
        header.pack_start(self.cancel_btn)
        self.go_btn = Gtk.Button(label="Đồng bộ", sensitive=False)
        self.go_btn.add_css_class("suggested-action")
        self.go_btn.connect("clicked", lambda *_: self._start())
        header.pack_end(self.go_btn)
        tv.add_top_bar(header)

        page = Adw.PreferencesPage()
        g_kind = Adw.PreferencesGroup(title="Loại session")
        self.sw_desktop = Adw.SwitchRow(title="Tab Code (Claude Desktop)", active=True)
        self.sw_cli = Adw.SwitchRow(title="Claude Code CLI", active=True)
        for w in (self.sw_desktop, self.sw_cli):
            g_kind.add(w)
        page.add(g_kind)

        g_prof = Adw.PreferencesGroup(title="Profile tham gia",
                                      description="Session của các profile được bật sẽ được chép qua lại cho đủ. "
                                                  "Session đã có (bản gốc hoặc bản sao, kể cả bản đã xóa) không "
                                                  "bị chép lại.")
        self.profile_rows: dict[str, Adw.SwitchRow] = {}
        names = list(dict.fromkeys([*sessions.desktop_profiles(self.pm), *sessions.cli_locations(self.pm)]))
        for p in names:
            label = "Claude gốc" if p == DEFAULT else (self.pm.store.get(p).get("display_name") or p)
            row = Adw.SwitchRow(title=label, active=True, subtitle=p if label != p and p != DEFAULT else "")
            self.profile_rows[p] = row
            g_prof.add(row)
        page.add(g_prof)

        g_opt = Adw.PreferencesGroup(title="Tùy chọn")
        self.sw_archived = Adw.SwitchRow(title="Gồm session đã lưu trữ", active=False)
        self.sw_stop = Adw.SwitchRow(title="Dừng Claude Desktop đang mở",
                                     subtitle="Dừng, chép rồi tự mở lại. Tắt: bỏ qua profile đang mở.", active=False)
        g_opt.add(self.sw_archived)
        g_opt.add(self.sw_stop)
        page.add(g_opt)

        self.g_preview = Adw.PreferencesGroup(title="Xem trước")
        self.summary = Adw.ActionRow(title="Đang tính…")
        self.summary.add_css_class("property")
        self.g_preview.add(self.summary)
        self.progress = Gtk.ProgressBar(show_text=True, visible=False, margin_top=12)
        self.g_preview.add(self.progress)
        self.preview_rows: list[Gtk.Widget] = []
        page.add(self.g_preview)
        tv.set_content(page)
        self.set_child(tv)

        for w in (self.sw_desktop, self.sw_cli, self.sw_archived, self.sw_stop, *self.profile_rows.values()):
            w.connect("notify::active", lambda *_: GLib.idle_add(lambda: (self._replan(), False)[1]))
        self.connect("close-attempt", lambda *_: self._on_cancel())
        self._replan()

    # ------------------------------------------------------------- xem trước
    def _options(self) -> dict:
        kinds = tuple(k for k, sw in ((DESKTOP, self.sw_desktop), (CLI, self.sw_cli)) if sw.get_active())
        profiles = [p for p, row in self.profile_rows.items() if row.get_active()]
        return {"kinds": kinds, "profiles": profiles, "include_archived": self.sw_archived.get_active(),
                "stop_running": self.sw_stop.get_active()}

    def _replan(self) -> None:
        if self._running:
            return
        self._token += 1
        token = self._token
        opts = self._options()
        self.go_btn.set_sensitive(False)
        self.summary.set_title("Đang tính…")
        self.summary.set_subtitle("")
        pm = self.pm

        def done(plan: SyncPlan) -> None:
            if token == self._token and not self._running:
                self._show_plan(plan)

        def failed(e: Exception) -> None:
            if token == self._token:
                self.summary.set_title("Không lập được kế hoạch")
                self.summary.set_subtitle(str(e))

        run_async(lambda: sessions.plan_sync(pm, ledger=sessions.Ledger(), **opts), done, failed)

    def _label(self, p: str) -> str:
        return self.profile_rows[p].get_title() if p in self.profile_rows else p

    def _show_plan(self, plan: SyncPlan) -> None:
        self.plan = plan
        for r in self.preview_rows:
            self.g_preview.remove(r)
        self.preview_rows = []
        n = len(plan.items)
        if n:
            self.summary.set_title(f"Sẽ chép {n} session")
            self.summary.set_subtitle(f"Tối đa ~{human_size(plan.total_bytes)} dung lượng đĩa")
        else:
            self.summary.set_title("Mọi profile đã đủ session")
            self.summary.set_subtitle("Không có gì cần chép.")
        notes = []
        if plan.skipped_running:
            notes.append(("media-playback-pause-symbolic", "Bỏ qua vì Claude Desktop đang mở",
                          ", ".join(self._label(p) for p in plan.skipped_running)
                          + " — bật “Dừng Claude Desktop đang mở” để chép cả vào đây"))
        if plan.to_stop:
            notes.append(("view-refresh-symbolic", "Sẽ dừng rồi mở lại",
                          ", ".join(self._label(p) for p in plan.to_stop)))
        if plan.unready:
            notes.append(("dialog-information-symbolic", "Chưa từng mở tab Code",
                          ", ".join(self._label(p) for p in plan.unready)
                          + " — mở Claude Desktop của profile này, vào tab Code một lần"))
        for icon, title, sub in notes:
            r = Adw.ActionRow(title=title, subtitle=sub, subtitle_lines=3)
            r.add_prefix(Gtk.Image(icon_name=icon))
            self._add_preview(r)
        for it in plan.items[:PREVIEW_LIMIT]:
            r = Adw.ActionRow(title=it.session.title, use_markup=False, title_lines=1,
                              subtitle=f"{sessions.KIND_LABELS[it.session.kind]} · {self._label(it.session.profile)}"
                                       f" → {self._label(it.dst)} · {human_size(it.session.size)}")
            self._add_preview(r)
        if n > PREVIEW_LIMIT:
            self._add_preview(Adw.ActionRow(title=f"… và {n - PREVIEW_LIMIT} session khác"))
        self.go_btn.set_sensitive(n > 0)

    def _add_preview(self, row: Gtk.Widget) -> None:
        self.g_preview.add(row)
        self.preview_rows.append(row)

    # ------------------------------------------------------------- chạy
    def _set_inputs(self, sensitive: bool) -> None:
        for w in (self.sw_desktop, self.sw_cli, self.sw_archived, self.sw_stop, *self.profile_rows.values()):
            w.set_sensitive(sensitive)

    def _start(self) -> None:
        plan = self.plan
        if not plan or not plan.items or self._running:
            return
        self._running = True
        self._cancel.clear()
        self._set_inputs(False)
        self.go_btn.set_sensitive(False)
        self.cancel_btn.set_label("Dừng")
        self.set_can_close(False)
        self.progress.set_visible(True)
        self.progress.set_fraction(0)
        pm = self.pm

        def progress(i: int, n: int, item) -> None:
            text = f"{i}/{n}" + (f" · {item.session.title[:40]} → {self._label(item.dst)}" if item else "")
            GLib.idle_add(lambda: (self.progress.set_fraction(i / n if n else 1), self.progress.set_text(text),
                                   False)[-1])

        def work():
            for p in plan.to_stop:
                GLib.idle_add(lambda p=p: (self.progress.set_text(f"Đang dừng {self._label(p)}…"), False)[-1])
                sessions.stop_profile(pm, p)
            try:
                return sessions.run_sync(pm, plan, ledger=sessions.Ledger(), progress=progress, cancel=self._cancel)
            finally:
                for p in plan.to_stop:
                    try:
                        pm.launch(p)
                    except Exception:  # noqa: BLE001 — mở lại lỗi không được nuốt kết quả chép
                        pass

        run_async(work, self._finished, self._failed)

    def _finished(self, res) -> None:
        ok, errors = res
        self._running = False
        self.set_can_close(True)
        total = len(self.plan.items) if self.plan else 0
        self.win.log(f"Đồng bộ session: đã chép {len(ok)}/{total}" + (f", lỗi {len(errors)}" if errors else ""))
        msg = f"Đã đồng bộ {len(ok)} session" if len(ok) == total else f"Đã chép {len(ok)}/{total} session"
        self.win.toast_overlay.add_toast(Adw.Toast(title=msg, timeout=5))
        if errors:
            body = "\n".join(f"• {it.session.title[:50]} → {self._label(it.dst)}: {e}" for it, e in errors[:12])
            error_dialog(self.win, f"{len(errors)} session không chép được", body)
        self.force_close()
        self.win._tick()
        if self.on_done:
            self.on_done()

    def _failed(self, e: Exception) -> None:
        self._running = False
        self.set_can_close(True)
        self._set_inputs(True)
        self.cancel_btn.set_label("Hủy")
        self.progress.set_visible(False)
        error_dialog(self.win, "Đồng bộ thất bại", e)
        self._replan()

    def _on_cancel(self) -> None:
        if self._running:
            self._cancel.set()  # dừng sau session đang chép (không để lại file dở)
            self.cancel_btn.set_sensitive(False)
            self.progress.set_text("Đang dừng sau session hiện tại…")
        else:
            self.force_close()
