"""Smoke test GUI cho trang Sessions + Đồng bộ (tự dựng sandbox, KHÔNG dùng dữ liệu thật).

  python3 tools/gui_smoke_sessions.py <out_dir>

Script tự đặt HOME/XDG_CONFIG_HOME vào <out_dir>/sb trước khi nạp app. Muốn chụp ảnh khi cửa sổ bị che
(Wayland không vẽ frame), chạy trong compositor headless:

  dbus-run-session -- mutter --headless --no-x11 --wayland --wayland-display=cpm-smoke \
      --virtual-monitor 1280x900 -- env WAYLAND_DISPLAY=cpm-smoke python3 tools/gui_smoke_sessions.py <out_dir>
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import uuid

OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
SB = os.path.join(OUT, "sb")
shutil.rmtree(SB, ignore_errors=True)
os.makedirs(SB)
os.environ["HOME"] = os.path.join(SB, "home")
os.environ["XDG_CONFIG_HOME"] = os.path.join(SB, "config")
os.makedirs(os.environ["HOME"])

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CLAUDE = os.path.join(SB, "home/.claude")
CWD = os.path.join(SB, "work/proj-a")
SLUG = CWD.replace("/", "-")
SETTINGS = {
    "dummy_root": f"{SB}/dummy", "app_dir": f"{SB}/apps", "desktop_dir": f"{SB}/Desktop",
    "icon_dir": f"{SB}/icons/hicolor/256x256/apps", "mimeapps": f"{SB}/mimeapps.list",
    "default_data_dir": f"{SB}/config-Claude", "launcher": f"{SB}/bin/claude-profile-launch",
    "appid_so": f"{SB}/none.so", "cli_root": f"{SB}/cli", "cli_binary": "/bin/true", "wrapper_dir": f"{SB}/bin",
    "claude_desktop_bin": "/bin/true", "desktop_claude_dir": CLAUDE, "route_guard_seconds": 0,
}


def jl(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


def transcript(root: str, cli_id: str, text: str, entry: str = "claude-desktop") -> None:
    d = os.path.join(root, "projects", SLUG)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{cli_id}.jsonl"), "w", encoding="utf-8") as f:
        f.write(jl({"type": "user", "sessionId": cli_id, "cwd": CWD, "entrypoint": entry,
                    "timestamp": "2026-12-23T08:00:00Z", "message": {"role": "user", "content": text}}))
        f.write(jl({"type": "assistant", "sessionId": cli_id, "message": {"content": "ok"}}))


def desktop(data_dir: str, title: str, activity: int, archived: bool = False) -> str:
    cli_id = str(uuid.uuid4())
    lid = f"local_{uuid.uuid4()}"
    d = os.path.join(data_dir, "claude-code-sessions", "acct", "org")
    os.makedirs(d, exist_ok=True)
    meta = {"sessionId": lid, "cliSessionId": cli_id, "cwd": CWD, "title": title, "createdAt": activity - 5000,
            "lastActivityAt": activity, "isArchived": archived, "model": "m"}
    with open(os.path.join(d, f"{lid}.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    transcript(CLAUDE, cli_id, title)
    return lid


def seed() -> None:
    os.makedirs(os.path.join(os.environ["XDG_CONFIG_HOME"], "claude-profile-manager"))
    with open(os.path.join(os.environ["XDG_CONFIG_HOME"], "claude-profile-manager/settings.json"), "w") as f:
        json.dump(SETTINGS, f)
    os.makedirs(CWD)
    import time
    now = int(time.time() * 1000)
    for p in ("alpha", "beta", "gamma"):
        os.makedirs(f"{SB}/dummy/{p}")
    os.makedirs(f"{SB}/dummy/gamma/claude-code-sessions/acct/org")  # gamma: đã vào tab Code, chưa có session
    desktop(f"{SB}/dummy/alpha", "Sửa lỗi đăng nhập <b>", now - 60_000)
    desktop(f"{SB}/dummy/alpha", "Phiên cũ đã lưu trữ", now - 86_400_000 * 3, archived=True)
    desktop(f"{SB}/config-Claude", "Viết README cho dự án", now - 3_600_000)
    transcript(f"{SB}/cli/beta", str(uuid.uuid4()), "Phiên CLI của beta", entry="cli")
    os.makedirs(f"{SB}/cli/alpha")  # alpha đã dùng CLI; gamma chưa → không nhận session CLI


seed()

import claude_profile_manager.ui  # noqa: E402,F401
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from claude_profile_manager import sessions  # noqa: E402
from claude_profile_manager.ui import app as app_mod  # noqa: E402
from claude_profile_manager.ui.sync_dialog import SyncDialog  # noqa: E402
from screenshot import render  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def _all(widget, cls):
    out, stack = [], [widget] if widget else []
    while stack:
        w = stack.pop()
        if isinstance(w, cls):
            out.append(w)
        c = w.get_first_child()
        while c:
            stack.append(c)
            c = c.get_next_sibling()
    return out


def rows(page) -> list[Adw.ActionRow]:
    return [r for r in _all(page.list_box, Adw.ActionRow) if r.get_title() and r.get_parent() is not None]


def titles(page) -> list[str]:
    return sorted(r.get_title() for r in rows(page))


def count_desktop(profile: str) -> int:
    base = SETTINGS["default_data_dir"] if profile == "default" else f"{SB}/dummy/{profile}"
    d = os.path.join(base, "claude-code-sessions/acct/org")
    return len([e for e in os.listdir(d) if e.startswith("local_")]) if os.path.isdir(d) else 0


def main() -> int:
    app = app_mod.App()
    app.set_application_id(None)
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    steps = []

    def run_steps():
        if not steps:
            ok = all(r[1] for r in results)
            print(f"\n{sum(r[1] for r in results)}/{len(results)} checks passed", flush=True)
            app.exit_code = 0 if ok else 1
            app.quit()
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

    def s_open():
        win = app.win
        win.activate_action("win.sessions", None)
        check("Ctrl+E action opens Sessions", win.current == "__sessions__", win.current)

    def s_listed():
        win, page = app.win, app.win.sessions_page
        check("list page visible", page.stack.get_visible_child_name() == "list", page.stack.get_visible_child_name())
        t = titles(page)
        check("lists desktop + cli sessions (archived hidden)",
              t == sorted(["Sửa lỗi đăng nhập <b>", "Viết README cho dự án", "Phiên CLI của beta"]), str(t))
        check("markup chars shown literally", any("<b>" in x for x in t))
        check("profile filter has entries", page.profile_dd.get_model().get_n_items() == 4,
              str(page.profile_dd.get_model().get_n_items()))
        render(win, os.path.join(OUT, "sessions-list.png"))
        page.archived_btn.set_active(True)

    def s_archived():
        page = app.win.sessions_page
        check("archived toggle shows archived", "Phiên cũ đã lưu trữ" in titles(page), str(titles(page)))
        page.archived_btn.set_active(False)
        page.kind_group.set_active_name("cli")

    def s_kind():
        page = app.win.sessions_page
        check("kind filter CLI", titles(page) == ["Phiên CLI của beta"], str(titles(page)))
        page.kind_group.set_active_name("all")
        page.search.set_text("readme")

    def s_search():
        page = app.win.sessions_page
        check("search filters", titles(page) == ["Viết README cho dự án"], str(titles(page)))
        page.search.set_text("khongcogi")

    def s_empty():
        page = app.win.sessions_page
        check("empty state on no match", page.stack.get_visible_child_name() == "empty")
        check("empty title", page.empty.get_title() == "Không có session phù hợp", page.empty.get_title())
        page.search.set_text("")

    def s_copy():
        page = app.win.sessions_page
        s = next(x for x in page.all if x.title == "Viết README cho dự án")
        check("targets exclude source", "default" not in page.targets(s) and "gamma" in page.targets(s),
              str(page.targets(s)))
        page.copy(s, "gamma")

    def s_after_copy():
        win, page = app.win, app.win.sessions_page
        check("copy created metadata in gamma", count_desktop("gamma") == 1, str(count_desktop("gamma")))
        check("source untouched", count_desktop("default") == 1)
        check("ledger written", os.path.exists(os.path.join(os.environ["XDG_CONFIG_HOME"],
                                                            "claude-profile-manager/session-sync.json")))
        subs = [r.get_subtitle() or "" for r in rows(page) if r.get_title() == "Viết README cho dự án"]
        check("rows show 'cũng có ở'", any("cũng có ở" in x for x in subs), str(subs))
        render(win, os.path.join(OUT, "sessions-copied.png"))
        # kéo-thả: thả vào beta (đã có code dir? không → báo lỗi chưa vào tab Code)
        s = next(x for x in page.all if x.title == "Sửa lỗi đăng nhập <b>" and x.profile == "alpha")
        win.set_drop_mode(s)
        cands = sorted(r.key for r in _all(win.listbox, Gtk.ListBoxRow) if r.has_css_class("drop-candidate"))
        check("drop mode highlights other profiles only", cands == ["beta", "gamma"], str(cands))
        win.set_drop_mode(None)
        win._drop_session("gamma", s.key_str)

    def s_after_drop():
        check("drop copied into gamma", count_desktop("gamma") == 2, str(count_desktop("gamma")))
        app.win.sessions_page.open_sync()

    def s_sync_preview():
        win = app.win
        d = win.get_visible_dialog()
        check("sync dialog open", isinstance(d, SyncDialog))
        if not isinstance(d, SyncDialog):
            return
        check("sync preview computed", d.plan is not None, d.summary.get_title())
        if d.plan:
            unready = set(d.plan.unready)
            check("beta reported unready (no Code tab)", "beta" in unready, str(unready))
            dsts = sorted({(it.session.title, it.dst) for it in d.plan.items})
            check("plan items exact", dsts == [("Phiên CLI của beta", "alpha"), ("Phiên CLI của beta", "default"),
                                                ("Sửa lỗi đăng nhập <b>", "default"),
                                                ("Viết README cho dự án", "alpha")], str(dsts))
            check("plan never re-copies what gamma has",
                  not any(it.dst == "gamma" and it.session.title in ("Viết README cho dự án", "Sửa lỗi đăng nhập <b>")
                          for it in d.plan.items), str(dsts))
        render(win, os.path.join(OUT, "sessions-sync.png"))
        d._start()

    def s_sync_done():
        win = app.win
        check("sync dialog closed", not isinstance(win.get_visible_dialog(), SyncDialog))
        plan = sessions.plan_sync(win.pm, ledger=sessions.Ledger())
        check("second plan empty (idempotent)", not plan.items, str([(i.session.title, i.dst) for i in plan.items]))
        check("default got alpha session", count_desktop("default") == 2, str(count_desktop("default")))
        render(win, os.path.join(OUT, "sessions-after-sync.png"))

    steps += [(s_open, 1500), (s_listed, 600), (s_archived, 600), (s_kind, 600), (s_search, 600), (s_empty, 600),
              (s_copy, 2000), (s_after_copy, 1500), (s_after_drop, 2000), (s_sync_preview, 4000),
              (s_sync_done, 2500)]
    app.exit_code = 1
    app.connect("activate", lambda *_: GLib.timeout_add(1500, run_steps))
    app.run([sys.argv[0]])
    return app.exit_code


if __name__ == "__main__":
    Adw.init()
    sys.exit(main())
