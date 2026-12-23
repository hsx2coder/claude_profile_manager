"""Smoke test GUI end-to-end (chạy trên sandbox, KHÔNG dùng dữ liệu thật).

  XDG_CONFIG_HOME=<sandbox>/config python3 tools/gui_smoke.py <out_dir>

Yêu cầu settings.json của sandbox trỏ cli_binary tới CLI giả và claude_desktop_bin=/bin/true.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_profile_manager.ui  # noqa: E402,F401
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from claude_profile_manager import cli_auth  # noqa: E402
from claude_profile_manager.ui import app as app_mod  # noqa: E402
from claude_profile_manager.ui.dialogs import CreateProfileDialog  # noqa: E402
from claude_profile_manager.ui.cli_login import CliLoginDialog  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screenshot import render  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else "."
results: list[tuple[str, bool, str]] = []


def _all(widget, cls):
    out = []
    stack = [widget] if widget else []
    while stack:
        w = stack.pop()
        if isinstance(w, cls):
            out.append(w)
        c = w.get_first_child()
        while c:
            stack.append(c)
            c = c.get_next_sibling()
    return out


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def find_dialog(win, cls):
    d = win.get_visible_dialog()
    return d if isinstance(d, cls) else None


def main() -> int:
    app = app_mod.App()
    app.set_application_id(None)
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    steps = []

    def run_steps():
        if not steps:
            ok = all(r[1] for r in results)
            print(f"\n{sum(r[1] for r in results)}/{len(results)} checks passed", flush=True)
            app.quit()
            app.exit_code = 0 if ok else 1
            return False
        fn, delay = steps.pop(0)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"step {fn.__name__} raised", False, str(e))
        GLib.timeout_add(delay, run_steps)
        return False

    def s_open_create():
        win = app.win
        win.activate_action("win.new", None)
        d = find_dialog(win, CreateProfileDialog)
        check("create dialog opens", d is not None)
        d.name_row.set_text("Bad Name!")
        check("invalid name disables Tạo", not d.create_btn.get_sensitive())
        d.name_row.set_text("work")
        check("existing name rejected", not d.create_btn.get_sensitive())
        d.name_row.set_text("smoke")
        check("valid name enables Tạo", d.create_btn.get_sensitive())
        d.display_row.set_text("Smoke & <Test>")
        d.source_row.set_selected(1)  # Claude gốc
        d.scope_row.set_selected(0)   # chỉ cấu hình
        d.launch_row.set_active(False)
        d.route_row.set_active(True)
        d.wrapper_row.set_active(True)
        d.seed_row.set_active(True)

    def s_submit_create():
        win = app.win
        d = find_dialog(win, CreateProfileDialog)
        render(win, os.path.join(OUT, "smoke-create.png"))
        d._create()

    def s_after_create():
        win = app.win
        pm = win.pm
        check("profile created", "smoke" in pm.discover())
        check("create dialog closed", find_dialog(win, CreateProfileDialog) is None)
        check("sidebar selects new profile", win.current == "smoke", win.current)
        p = pm.get("smoke")
        check("desktop entry + icon", p.has_app_desktop and p.has_icon)
        check("display name with markup chars kept", p.display_name == "Smoke & <Test>", p.display_name)
        check("route → smoke", pm.route_target() == "smoke", pm.route_target())
        check("wrapper created", os.path.exists(cli_auth.wrapper_path(pm.s, "smoke")))
        check("config-only clone copied desktop config",
              os.path.exists(os.path.join(p.data_dir, "claude_desktop_config.json")))
        win.page.stack.set_visible_child_name("cli")

    def s_status_before():
        win = app.win
        check("CLI status shows not logged in", "Chưa đăng nhập" in win.page.cli_status_row.get_title(),
              win.page.cli_status_row.get_title())
        win.cli_login("smoke")

    def s_login_setup():
        win = app.win
        d = find_dialog(win, CliLoginDialog)
        check("login dialog opens", d is not None)
        check("login dialog starts at setup", d.stack.get_visible_child_name() == "setup")
        d.mode_row.set_selected(d.mode_keys.index("manual"))  # test: không mở trình duyệt thật
        d.email_row.set_text("smoke@example.com")
        render(win, os.path.join(OUT, "smoke-login-setup.png"))
        d.start()

    def s_type_code():
        win = app.win
        d = find_dialog(win, CliLoginDialog)
        check("login progress page", d.stack.get_visible_child_name() == "progress")
        check("login link captured via BROWSER helper", d.url_source == "helper" and "oauth" in d.url, d.url)
        meta = win.pm.store.get("smoke")["cli"]
        check("login choices saved", meta["login_browser"] == "manual" and meta["email"] == "smoke@example.com")
        render(win, os.path.join(OUT, "smoke-login.png"))
        d.view.term.feed_child(b"smoke@example.com\n")

    def s_close_terminal():
        win = app.win
        d = find_dialog(win, CliLoginDialog)
        txt = d._terminal_text()
        check("terminal ran login in isolated dir", "cli/smoke" in (txt or ""), (txt or "")[-160:].replace("\n", " | "))
        check("terminal env stripped CLAUDECODE", "CLAUDECODE=1" not in (txt or ""))
        check("login email passed", "--email smoke@example.com" in (txt or ""))
        check("login result page", d.stack.get_visible_child_name() == "result")
        check("login result success", d.result_page.get_title() == "Đã đăng nhập", d.result_page.get_title())
        render(win, os.path.join(OUT, "smoke-login-done.png"))
        sess = d.session_dir
        d._finish()
        check("login session dir cleaned", not os.path.exists(sess), sess)

    def s_status_after():
        win = app.win
        title = win.page.cli_status_row.get_title()
        check("CLI status now logged in", "Đã đăng nhập" in title and "smoke@example.com" in title, title)
        check("sidebar CLI state true", win.cli_state.get("smoke") is True)
        render(win, os.path.join(OUT, "smoke-cli-logged.png"))
        # env var thêm qua store + cập nhật wrapper
        win.pm.store.update("smoke", cli={"env": {"ANTHROPIC_MODEL": "claude-opus-5-5"}})
        win.after_cli_meta_change("smoke")
        txt = open(cli_auth.wrapper_path(win.pm.s, "smoke")).read()
        check("wrapper refreshed with env", "ANTHROPIC_MODEL" in txt)
        # đổi màu + lưu desktop
        page = win.page
        page.d_color_auto.set_active(False)
        from claude_profile_manager.ui.common import rgba_from_hex

        page.d_color.set_rgba(rgba_from_hex("#14b8a6"))
        page.d_letter.set_text("S")
        page._save_desktop()

    def s_after_save():
        from claude_profile_manager import icons

        win = app.win
        p = win.pm.get("smoke")
        check("icon recolored", icons.read_badge_color(p.icon_path) == "#14b8a6",
              str(icons.read_badge_color(p.icon_path)))
        win.pm.rename("smoke", "smoke2")
        win.refresh(select="smoke2")
        check("rename moved profile", "smoke2" in win.pm.discover() and "smoke" not in win.pm.discover())
        check("rename kept route", win.pm.route_target() == "smoke2")
        check("rename moved CLI login", os.path.exists(os.path.join(win.pm.s.cli_root, "smoke2", ".credentials.json")))
        check("rename moved wrapper", os.path.exists(cli_auth.wrapper_path(win.pm.s, "smoke2")))

    def s_dispatch_route_popup():
        win = app.win
        win.set_route("popup")
        check("route popup", win.pm.route_target() == "popup")
        win.select("smoke2")
        btns = [b for b in _all(win.page, Gtk.Button) if b.get_action_name() == "win.remove"]
        check("header trash button bound to win.remove", bool(btns))
        labels = [b.get_label() or "" for b in _all(win.page, Gtk.Button)]
        check("danger zone delete button", any("Xóa" in x for x in labels), str(labels[:30]))
        win.activate_action("win.remove", None)

    def s_confirm_remove():
        win = app.win
        d = win.get_visible_dialog()
        check("remove confirm dialog open", isinstance(d, Adw.AlertDialog))
        if not isinstance(d, Adw.AlertDialog):
            return
        rows = [r for r in _all(d.get_extra_child(), Adw.SwitchRow)]
        check("remove dialog has 2 switches", len(rows) == 2, str(len(rows)))
        rows[0].set_active(True)   # Giữ lại dữ liệu
        rows[1].set_active(True)   # Xóa cấu hình CLI
        d.emit("response", "ok")  # giống bấm nút "Xóa"
        d.force_close()

    def s_after_remove():
        win = app.win
        check("removed", "smoke2" not in win.pm.discover())
        check("CLI dir removed", not os.path.exists(os.path.join(win.pm.s.cli_root, "smoke2")))
        kept = [e for e in os.listdir(win.pm.removed_root())] if os.path.isdir(win.pm.removed_root()) else []
        check("kept data moved to .removed", any(e.startswith("smoke2-") for e in kept), str(kept))
        check("back to dashboard", win.current == "__dashboard__")
        render(win, os.path.join(OUT, "smoke-final.png"))

    steps += [(s_open_create, 1200), (s_submit_create, 2500), (s_after_create, 2500), (s_status_before, 800), (s_login_setup, 1800), (s_type_code, 1500),
              (s_close_terminal, 2500), (s_status_after, 2500), (s_after_save, 1500), (s_dispatch_route_popup, 800),
              (s_confirm_remove, 2500), (s_after_remove, 500)]
    app.exit_code = 1
    app.connect("activate", lambda *_: GLib.timeout_add(1200, run_steps))
    app.run([sys.argv[0]])
    return app.exit_code


if __name__ == "__main__":
    Adw.init()
    sys.exit(main())
