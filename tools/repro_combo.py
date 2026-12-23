"""Tái hiện crash: chọn một mục trong popup của ComboRow (giống click chuột thật).

  XDG_CONFIG_HOME=<sandbox>/config python3 tools/repro_combo.py [route|mode] [index]
Thoát mã 0 = không crash. Crash = tiến trình chết bằng SIGSEGV (-11).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_profile_manager.ui  # noqa: E402,F401
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from claude_profile_manager.ui import app as app_mod  # noqa: E402

WHICH = sys.argv[1] if len(sys.argv) > 1 else "route"
INDEX = int(sys.argv[2]) if len(sys.argv) > 2 else 0


def find(widget: Gtk.Widget, cls):
    if isinstance(widget, cls):
        return widget
    c = widget.get_first_child()
    while c:
        r = find(c, cls)
        if r:
            return r
        c = c.get_next_sibling()
    return None


def main() -> int:
    app = app_mod.App()
    app.set_application_id(None)
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)

    def step1():
        win = app.win
        if WHICH == "route":
            combo = win.route_combo
        else:
            names = win.pm.discover()
            win.select(names[0])
            win.page.stack.set_visible_child_name("cli")
            combo = win.page.c_mode
        combo.activate()  # mở popover
        app.combo = combo
        GLib.timeout_add(600, step2)
        return False

    def step2():
        combo = app.combo
        lv = None
        pops = list(_popovers(combo))
        print("popovers:", [(type(p).__name__, p.get_visible()) for p in pops], flush=True)
        for pop in pops:
            lv = find(pop, Gtk.ListView)
            if lv:
                print("listview model n =", lv.get_model().get_n_items() if lv.get_model() else None, flush=True)
                break
        if not lv:
            print("không tìm thấy ListView trong popover")
            app.quit()
            return False
        print(f"activate item {INDEX} trong {WHICH} (selected={combo.get_selected()})", flush=True)
        combo.connect("notify::selected", lambda c, _p: print("  notify::selected ->", c.get_selected(), flush=True))
        lv.connect("activate", lambda _l, pos: print("  listview activate", pos, flush=True))
        # đúng đường đi của click chuột (backtrace #6-#7: gtk_widget_activate_action → gtk_list_view_activate_item)
        lv.get_model().set_selected(INDEX)  # single-click-activate: click chọn mục trước rồi mới activate
        ok = lv.activate_action("list.activate-item", GLib.Variant("u", INDEX))
        print("action ok", ok, flush=True)

        def finish():
            print("logs:", app.win.logs[-3:], flush=True)
            print("OK, không crash; selected =", combo.get_selected(), flush=True)
            app.quit()
            return False

        GLib.timeout_add(800, finish)
        return False

    app.connect("activate", lambda *_: GLib.timeout_add(800, step1))
    app.run([sys.argv[0]])
    return 0


def _popovers(w: Gtk.Widget):
    stack = [w]
    while stack:
        x = stack.pop()
        if isinstance(x, Gtk.Popover):
            yield x
        c = x.get_first_child()
        while c:
            stack.append(c)
            c = c.get_next_sibling()


if __name__ == "__main__":
    sys.exit(main())
