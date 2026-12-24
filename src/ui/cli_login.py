"""Hộp thoại đăng nhập Claude Code CLI cho một profile, theo từng bước.

1. Chọn loại tài khoản, email, cách mở trang đăng nhập (cửa sổ riêng tư để chọn đúng tài khoản).
2. Chạy `claude auth login` trong terminal nhúng với CLAUDE_CONFIG_DIR của profile. BROWSER trỏ tới
   script ghi lại liên kết → app tự mở liên kết theo lựa chọn, hiện nút mở lại/sao chép.
3. Kiểm tra `claude auth status`, báo kết quả, tùy chọn tạo lệnh claude-<tên>.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, GLib, Gtk, Pango

from .. import browsers, cli_auth
from .common import copy_to_clipboard, error_dialog, run_async, tilde, toast
from .terminal_view import TerminalView

if TYPE_CHECKING:
    from .window import MainWindow

METHOD_HELP = {
    "claudeai": ("Gói Claude (Pro / Max / Team / Enterprise)", "Đăng nhập bằng tài khoản claude.ai — phổ biến nhất"),
    "console": ("Anthropic Console (API)", "Tính phí theo lượng dùng API trên console.anthropic.com"),
    "sso": ("SSO doanh nghiệp", "Đăng nhập qua hệ thống SSO của công ty"),
}
URL_RE = re.compile(r"https://[^\s\x1b\]]*oauth[^\s\x1b\]]*")


class CliLoginDialog(Adw.Dialog):
    def __init__(self, win: "MainWindow", name: str, on_done: Callable[[bool], None] | None = None) -> None:
        p = win.pm.get(name)
        super().__init__(title=f"Đăng nhập Claude Code — {p.display_name}", content_width=760, content_height=700)
        self.win = win
        self.pm = win.pm
        self.name = name
        self.on_done = on_done
        self.meta = self.pm.store.get(name)
        self.binary = cli_auth.find_binary(self.pm.s)
        self.browsers = browsers.detect()
        self.session_dir = ""
        self.url = ""
        self.url_source = ""
        self._poll_id = 0
        self._ticks = 0
        self._cancelled = False
        self.logged_in = False
        self.view: TerminalView | None = None

        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.add_named(self._build_setup(), "setup")
        self.progress_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=6,
                                    margin_bottom=12, margin_start=16, margin_end=16)
        self.stack.add_named(self.progress_box, "progress")
        self.result_page = Adw.StatusPage()
        self.stack.add_named(self.result_page, "result")
        tv.set_content(self.stack)
        bar = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=10, margin_bottom=12)
        bar.append(self.start_btn)
        tv.add_bottom_bar(bar)
        self.bottom_bar = bar
        # đổi hiển thị widget khác (thanh dưới) — không đụng tới chính stack trong tín hiệu của nó
        self.stack.connect("notify::visible-child-name",
                           lambda st, _p: bar.set_visible(st.get_visible_child_name() == "setup"))
        self.set_child(tv)
        self.connect("closed", self._on_closed)

    # ---------------------------------------------------------------- bước 1
    def _build_setup(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        cdir = cli_auth.config_dir(self.pm.s, self.name, self.meta)
        intro = Adw.PreferencesGroup(
            description=(f"Tài khoản đăng nhập ở đây chỉ dùng cho Claude Code của profile «{self.name}» "
                         f"(lưu trong {tilde(cdir)}). Các profile khác không bị ảnh hưởng.") if cdir else
            ("⚠ Profile này đang DÙNG CHUNG ~/.claude: đăng nhập sẽ thay tài khoản Claude Code mặc định của "
             "máy (lệnh `claude` thường). Muốn tách riêng, đổi \"Nơi lưu đăng nhập\" sang Riêng biệt."))
        page.add(intro)

        g = Adw.PreferencesGroup(title="Loại tài khoản")
        self.method_checks: dict[str, Gtk.CheckButton] = {}
        first: Gtk.CheckButton | None = None
        cur = self.meta["cli"].get("login_method", "claudeai")
        for key, (title, sub) in METHOD_HELP.items():
            chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            if first:
                chk.set_group(first)
            else:
                first = chk
            chk.set_active(key == cur)
            row = Adw.ActionRow(title=title, subtitle=sub, activatable_widget=chk)
            row.add_prefix(chk)
            g.add(row)
            self.method_checks[key] = chk
        page.add(g)

        g2 = Adw.PreferencesGroup(title="Email (tùy chọn)",
                                  description="Điền sẵn trên trang đăng nhập để tránh nhầm tài khoản.")
        self.email_row = Adw.EntryRow(title="Email tài khoản")
        self.email_row.set_text(self.meta["cli"].get("email", ""))
        g2.add(self.email_row)
        page.add(g2)

        g3 = Adw.PreferencesGroup(title="Mở trang đăng nhập bằng")
        self.mode_keys = list(browsers.LOGIN_BROWSER_MODES)
        self.mode_row = Adw.ComboRow(title="Cách mở", model=Gtk.StringList.new(list(browsers.LOGIN_BROWSER_MODES.values())))
        mode = self.meta["cli"].get("login_browser", "private")
        if mode == "private" and not self.browsers:
            mode = "default"
        self.mode_row.set_selected(self.mode_keys.index(mode) if mode in self.mode_keys else 0)
        g3.add(self.mode_row)
        dflt = browsers.default_browser(self.browsers)
        self.browser_ids = [""] + [b.id for b in self.browsers]
        labels = [f"Mặc định ({dflt.name})" if dflt else "Mặc định"] + [b.name for b in self.browsers]
        self.browser_row = Adw.ComboRow(title="Trình duyệt", model=Gtk.StringList.new(labels))
        bid = self.meta["cli"].get("browser", "")
        self.browser_row.set_selected(self.browser_ids.index(bid) if bid in self.browser_ids else 0)
        g3.add(self.browser_row)
        self.mode_hint = Gtk.Label(xalign=0, wrap=True, margin_top=8)
        self.mode_hint.add_css_class("dim-label")
        self.mode_hint.add_css_class("caption")
        g3.add(self.mode_hint)
        # chỉ đổi hiển thị widget khác, không đổi model của chính combo → an toàn trong notify
        self.mode_row.connect("notify::selected", lambda *_: self._update_mode_hint())
        self._update_mode_hint()
        page.add(g3)

        if not self.binary:
            g4 = Adw.PreferencesGroup()
            warn = Adw.ActionRow(title="Không tìm thấy Claude Code CLI",
                                 subtitle="Cài Claude Code hoặc chỉ đường dẫn trong Tùy chọn → Đường dẫn")
            warn.add_css_class("error")
            g4.add(warn)
            page.add(g4)
        self.start_btn = Gtk.Button(label="Bắt đầu đăng nhập", sensitive=bool(self.binary))
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.start_btn.connect("clicked", lambda *_: self.start())
        return page

    def _mode(self) -> str:
        return self.mode_keys[self.mode_row.get_selected()]

    def _browser_id(self) -> str:
        return self.browser_ids[self.browser_row.get_selected()]

    def _update_mode_hint(self) -> None:
        mode = self._mode()
        self.browser_row.set_visible(mode != "manual" and bool(self.browsers))
        hints = {
            "private": "Cửa sổ riêng tư không dùng phiên claude.ai đang đăng nhập trong trình duyệt → bạn chọn "
                       "đúng tài khoản cho profile này. Nếu đang mở sẵn cửa sổ riêng tư của lần đăng nhập trước, "
                       "hãy đóng nó trước (các cửa sổ riêng tư dùng chung một phiên).",
            "default": "Dùng tài khoản claude.ai đang đăng nhập trong trình duyệt. Nếu đó không phải tài khoản "
                       "muốn dùng cho profile này, đăng xuất trên trang hoặc chọn cửa sổ riêng tư.",
            "manual": "App hiện liên kết để bạn tự sao chép và mở ở trình duyệt/máy bất kỳ.",
        }
        if mode == "private" and not self.browsers:
            hints["private"] = "Không nhận ra trình duyệt hỗ trợ cửa sổ riêng tư — sẽ mở bằng trình duyệt mặc định."
        self.mode_hint.set_text(hints[mode])

    def _method(self) -> str:
        return next((k for k, c in self.method_checks.items() if c.get_active()), "claudeai")

    # ---------------------------------------------------------------- bước 2
    def start(self) -> None:
        if not self.binary:
            return
        method, email = self._method(), self.email_row.get_text().strip()
        mode, bid = self._mode(), self._browser_id()
        self.pm.store.update(self.name, cli={"login_method": method, "email": email,
                                             "login_browser": mode, "browser": bid})
        self.meta = self.pm.store.get(self.name)
        cdir = cli_auth.config_dir(self.pm.s, self.name, self.meta)
        if cdir:
            os.makedirs(cdir, mode=0o700, exist_ok=True)
        self._cleanup_session()
        self.session_dir = os.path.join(browsers.runtime_dir(), f"login-{self.name}-{secrets.token_hex(4)}")
        os.makedirs(self.session_dir, mode=0o700)
        helper = browsers.write_record_helper(os.path.join(self.session_dir, "browser.sh"),
                                              os.path.join(self.session_dir, "url"))
        argv = cli_auth.command_with_env(self.pm.s, self.name, self.meta, cli_auth.login_argv(self.binary, self.meta),
                                         extra={"BROWSER": helper})
        self.url, self.url_source, self._ticks, self._cancelled = "", "", 0, False
        self._build_progress()
        self.stack.set_visible_child_name("progress")
        self.win.log(f"[{self.name}] Đăng nhập CLI ({METHOD_HELP[method][0]}, {browsers.LOGIN_BROWSER_MODES[mode]})")
        self.view.run(argv, os.path.expanduser("~"))
        self._poll_id = GLib.timeout_add(300, self._poll)

    def _build_progress(self) -> None:
        box = self.progress_box
        child = box.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt
        head = Gtk.Box(spacing=10)
        head.append(Adw.Spinner())
        title = Gtk.Label(label="Đang chờ bạn đăng nhập trên trình duyệt…", xalign=0)
        title.add_css_class("title-3")
        head.append(title)
        box.append(head)
        email = self.meta["cli"].get("email")
        steps = Gtk.Label(xalign=0, wrap=True, label=(
            "1. Trên trang vừa mở, đăng nhập " + (f"tài khoản {email}" if email else "đúng tài khoản cho profile này")
            + ".\n2. Bấm Authorize / Cho phép.\n3. App tự nhận kết quả. Nếu trang hiện một mã, sao chép mã "
              "rồi bấm \"Dán mã\" bên dưới."))
        box.append(steps)

        links = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        links.add_css_class("boxed-list")
        self.link_row = Adw.ActionRow(title="Đang lấy liên kết đăng nhập…", subtitle_lines=1)
        self.link_row.add_prefix(Gtk.Image(icon_name="web-browser-symbolic"))
        self.open_btn = Gtk.Button(label="Mở lại", valign=Gtk.Align.CENTER, sensitive=False)
        self.open_btn.connect("clicked", lambda *_: self._open(self._mode()))
        self.alt_btn = Gtk.Button(valign=Gtk.Align.CENTER, sensitive=False)
        alt_mode = "default" if self._mode() == "private" else "private"
        self.alt_btn.set_label("Mở thường" if alt_mode == "default" else "Mở riêng tư")
        self.alt_btn.connect("clicked", lambda *_: self._open(alt_mode))
        self.copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Sao chép liên kết",
                                   valign=Gtk.Align.CENTER, sensitive=False)
        self.copy_btn.connect("clicked", lambda *_: copy_to_clipboard(self.win, self.url))
        for b in (self.open_btn, self.alt_btn, self.copy_btn):
            b.add_css_class("flat")
            self.link_row.add_suffix(b)
        links.append(self.link_row)
        box.append(links)

        actions = Gtk.Box(spacing=8)
        paste = Gtk.Button(label="Dán mã từ clipboard")
        paste.set_tooltip_text("Dán mã xác thực vào terminal rồi nhấn Enter")
        paste.connect("clicked", lambda *_: self._paste_code())
        actions.append(paste)
        spacer = Gtk.Box(hexpand=True)
        actions.append(spacer)
        cancel = Gtk.Button(label="Hủy")
        cancel.connect("clicked", lambda *_: self._cancel())
        actions.append(cancel)
        box.append(actions)

        exp = Gtk.Expander(label="Terminal", expanded=True)
        self.view = TerminalView(on_exit=self._exited)
        self.view.term.set_size(90, 12)
        self.view.set_size_request(-1, 240)
        exp.set_child(self.view)
        box.append(exp)

    def _poll(self) -> bool:
        self._ticks += 1
        url_file = os.path.join(self.session_dir, "url") if self.session_dir else ""
        if url_file and os.path.isfile(url_file):
            try:
                with open(url_file, encoding="utf-8") as fh:
                    url = fh.read().strip()
                os.remove(url_file)
            except OSError:
                url = ""
            if url.startswith(("https://", "http://")):
                self._set_url(url, "helper")
                self._open(self._mode(), auto=True)
        elif not self.url and self._ticks >= 8 and self.view:
            # CLI không gọi BROWSER (phiên bản khác?) → lấy liên kết in ra terminal, không tự mở thêm
            m = URL_RE.search(self._terminal_text())
            if m:
                self._set_url(m.group(0), "terminal")
        if self.view is not None and self.view.running:
            return True
        self._poll_id = 0
        return False

    def _terminal_text(self) -> str:
        term = self.view.term if self.view else None
        try:
            return (term.get_text_format(1) or "") if term is not None else ""
        except (AttributeError, TypeError):
            return ""

    def _set_url(self, url: str, source: str) -> None:
        self.url, self.url_source = url, source
        self.link_row.set_title("Liên kết đăng nhập")
        self.link_row.set_subtitle(url)
        for b in (self.open_btn, self.alt_btn, self.copy_btn):
            b.set_sensitive(True)
        if self._mode() == "manual":
            self.open_btn.set_label("Mở")

    def _open(self, mode: str, auto: bool = False) -> None:
        if not self.url:
            return
        if auto and mode == "manual":
            return
        try:
            argv = browsers.open_url(self.url, "default" if mode == "manual" else mode, self._browser_id())
            if argv and not auto:
                toast(self.win, "Đã mở trang đăng nhập")
        except OSError as e:
            error_dialog(self, "Không mở được trình duyệt", f"{e}\nHãy sao chép liên kết và mở thủ công.")

    def _paste_code(self) -> None:
        if not self.view:
            return
        clip = self.view.term.get_clipboard()

        def got(c, res) -> None:
            try:
                text = (c.read_text_finish(res) or "").strip()
            except GLib.Error:
                text = ""
            if not text or not self.view or not self.view.running:
                toast(self.win, "Clipboard trống")
                return
            self.view.term.feed_child((text.splitlines()[0] + "\r").encode())
            self.view.term.grab_focus()

        clip.read_text_async(None, got)

    def _cancel(self) -> None:
        self._cancelled = True
        if self.view and self.view.running:
            self.view.kill()
        self.close()

    def _exited(self, code: int) -> None:
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._cancelled:
            return
        name, meta = self.name, self.pm.store.get(self.name)
        run_async(lambda: cli_auth.status(self.pm.s, name, meta, binary=self.binary),
                  lambda st: self._show_result(code, st),
                  lambda e: self._show_result(code, {"error": str(e)}))

    # ---------------------------------------------------------------- bước 3
    def _show_result(self, code: int, st: dict) -> None:
        if self._cancelled:
            return
        ok, text = cli_auth.summarize_status(st)
        self.logged_in = ok
        self.win.set_cli_state(self.name, ok)
        self.win.log(f"[{self.name}] Kết thúc đăng nhập CLI (mã {code}): {text}")
        page = self.result_page
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        if ok:
            page.set_icon_name("emblem-ok-symbolic")
            page.set_title("Đã đăng nhập")
            who = cli_auth.account_label(st)
            page.set_description(f"Claude Code của profile «{self.name}» dùng tài khoản "
                                 f"{who or 'vừa đăng nhập'}.")
            wpath = cli_auth.wrapper_path(self.pm.s, self.name)
            self.wrapper_switch: Adw.SwitchRow | None = None
            if not os.path.exists(wpath):
                lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, width_request=420)
                lb.add_css_class("boxed-list")
                sw = Adw.SwitchRow(title=f"Tạo lệnh terminal {os.path.basename(wpath)}",
                                   subtitle="Gõ lệnh này ở terminal bất kỳ để dùng Claude Code với tài khoản trên",
                                   active=True)
                lb.append(sw)
                box.append(lb)
                self.wrapper_switch = sw
            row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            open_btn = Gtk.Button(label="Mở Claude Code")
            open_btn.add_css_class("pill")
            open_btn.connect("clicked", lambda *_: self._finish(open_cli=True))
            done = Gtk.Button(label="Xong")
            done.add_css_class("pill")
            done.add_css_class("suggested-action")
            done.connect("clicked", lambda *_: self._finish())
            row.append(open_btn)
            row.append(done)
            box.append(row)
        else:
            page.set_icon_name("dialog-warning-symbolic")
            page.set_title("Chưa đăng nhập được")
            detail = text if st.get("error") else f"Lệnh đăng nhập kết thúc với mã {code}."
            page.set_description(detail + "\nXem terminal bên dưới để biết chi tiết, rồi thử lại.")
            row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            back = Gtk.Button(label="Thử lại")
            back.add_css_class("pill")
            back.add_css_class("suggested-action")
            back.connect("clicked", lambda *_: self.stack.set_visible_child_name("setup"))
            close = Gtk.Button(label="Đóng")
            close.add_css_class("pill")
            close.connect("clicked", lambda *_: self.close())
            row.append(back)
            row.append(close)
            box.append(row)
            out = self._terminal_text().strip()
            if out:
                lbl = Gtk.Label(label="\n".join(out.splitlines()[-8:]), xalign=0, wrap=True, selectable=True,
                                wrap_mode=Pango.WrapMode.WORD_CHAR, width_request=520)
                lbl.add_css_class("mono")
                lbl.add_css_class("caption")
                box.append(lbl)
        page.set_child(box)
        self.stack.set_visible_child_name("result")

    def _finish(self, open_cli: bool = False) -> None:
        sw = getattr(self, "wrapper_switch", None)
        if sw is not None and sw.get_active():
            try:
                cli_auth.write_wrapper(self.pm.s, self.name, self.pm.store.get(self.name))
                self.pm.store.update(self.name, cli={"wrapper": True})
            except (OSError, FileExistsError) as e:
                error_dialog(self.win, "Không tạo được lệnh terminal", e)
        name = self.name
        self.close()
        if open_cli:
            self.win.open_cli(name)

    # ---------------------------------------------------------------- dọn dẹp
    def _cleanup_session(self) -> None:
        if self.session_dir and os.path.isdir(self.session_dir):
            shutil.rmtree(self.session_dir, ignore_errors=True)
        self.session_dir = ""

    def _on_closed(self, *_a) -> None:
        self._cancelled = True
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self.view and self.view.running:
            self.view.kill()
        self._cleanup_session()
        if self.on_done:
            self.on_done(self.logged_in)
