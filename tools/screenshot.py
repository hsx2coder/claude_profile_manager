"""Công cụ dev: render cửa sổ app ra PNG (dùng khi compositor không cho chụp màn hình).

  python3 tools/screenshot.py OUT.png [dashboard | profile:<name>[:overview|desktop|cli] | sessions | sync | create | prefs | dispatch]
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_profile_manager.ui  # noqa: E402,F401  (require_version)
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from claude_profile_manager.config import MetaStore, Settings  # noqa: E402
from claude_profile_manager.profiles import ProfileManager  # noqa: E402
from claude_profile_manager.ui import app as app_mod  # noqa: E402
from claude_profile_manager.ui.dialogs import CreateProfileDialog, PreferencesDialog  # noqa: E402


def render(win: Gtk.Window, out: str) -> None:
    w, h = win.get_width(), win.get_height()
    paintable = Gtk.WidgetPaintable.new(win)
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, w, h)
    node = snap.to_node()
    if node is None and win.get_child() is not None:
        # Wayland không gửi frame callback cho cửa sổ bị che → tự xếp layout rồi chụp lại
        win.get_child().allocate(w, h, -1, None)
        snap = Gtk.Snapshot()
        paintable.snapshot(snap, w, h)
        node = snap.to_node()
    if node is None:  # cửa sổ chưa vẽ xong khung đầu tiên
        print("skip render (chưa có frame)", out)
        return
    tex = win.get_renderer().render_texture(node, None)
    tex.save_to_png(out)
    print("saved", out, w, h)


def main() -> None:
    out = sys.argv[1]
    what = sys.argv[2] if len(sys.argv) > 2 else "dashboard"
    if os.environ.get("CPM_DARK"):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    app = app_mod.App()
    app.set_application_id(None)
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)

    def step() -> bool:
        win = app.win
        if what.startswith("profile:"):
            parts = what.split(":")
            win.select(parts[1])
            if len(parts) > 2:
                win.page.stack.set_visible_child_name(parts[2])
        elif what == "sessions":
            win.select("__sessions__")
        elif what == "sync":
            win.select("__sessions__")
            win.sessions_page.open_sync()
        elif what == "create":
            CreateProfileDialog(win).present(win)
        elif what.startswith("duplicate:"):
            CreateProfileDialog(win, source=what.split(":")[1]).present(win)
        elif what == "prefs":
            PreferencesDialog(win).present(win)
        elif what == "dispatch":
            from claude_profile_manager.ui.dispatcher import DispatcherWindow

            d = DispatcherWindow(app, ProfileManager(Settings.load(), MetaStore()), "claude://claude.ai/login?code=x")
            d.present()
            GLib.timeout_add(1800, lambda: (render(d, out), app.quit(), False)[2])
            return False
        delay = int(os.environ.get("CPM_DELAY", "1800"))
        GLib.timeout_add(delay, lambda: (render(win, out), app.quit(), False)[2])
        return False

    app.connect("activate", lambda *_: GLib.timeout_add(600, step))
    app.run([sys.argv[0]])


if __name__ == "__main__":
    main()
