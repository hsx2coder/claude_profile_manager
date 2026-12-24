"""Entry point.

  python3 -m src                 → mở GUI
  python3 -m src --dispatch URL  → popup chọn profile cho liên kết claude://
  python3 -m src <lệnh> ...      → dùng dòng lệnh (list, create, remove, route, ...)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import APP_NAME, VERSION, archive, browsers, cli_auth, integration, sessions
from .config import MetaStore, Settings
from .profiles import ProfileError, ProfileManager

COMMANDS = {"list", "create", "remove", "repair", "rename", "route", "launch", "stop",
            "cli-status", "cli-login", "cli-logout", "cli-run", "wrapper", "export", "import",
            "install", "uninstall", "sessions"}


def _pm() -> ProfileManager:
    return ProfileManager(Settings.load(), MetaStore())


def run_cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="claude-profile-manager", description=f"{APP_NAME} {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="Liệt kê profile").add_argument("--json", action="store_true")
    c = sub.add_parser("create", help="Tạo profile")
    c.add_argument("name")
    c.add_argument("--display-name", default="")
    c.add_argument("--color", default="")
    c.add_argument("--clone-from", default="")
    c.add_argument("--clone-mode", choices=["empty", "config", "full"], default="empty")
    c.add_argument("--no-desktop-shortcut", action="store_true")
    r = sub.add_parser("remove", help="Xóa profile")
    r.add_argument("name")
    r.add_argument("--keep-data", action="store_true")
    r.add_argument("--remove-cli", action="store_true")
    r.add_argument("-y", "--yes", action="store_true")
    sub.add_parser("repair", help="Tạo lại icon và .desktop ('default' = Claude gốc)").add_argument("name")
    rn = sub.add_parser("rename", help="Đổi tên profile")
    rn.add_argument("old")
    rn.add_argument("new")
    sub.add_parser("route", help="Đặt handler đăng nhập claude:// (popup|default|<profile>)").add_argument(
        "target", nargs="?", default="")
    la = sub.add_parser("launch", help="Mở Claude Desktop với profile")
    la.add_argument("name")
    la.add_argument("url", nargs="?", default="")
    sub.add_parser("stop", help="Dừng các tiến trình của profile").add_argument("name")
    sub.add_parser("cli-status", help="Trạng thái đăng nhập Claude Code CLI").add_argument("name")
    cl = sub.add_parser("cli-login", help="Đăng nhập Claude Code CLI cho profile (chạy trong terminal hiện tại)")
    cl.add_argument("name")
    cl.add_argument("--browser", choices=["private", "default", "manual"], default=None,
                    help="Cách mở trang đăng nhập (mặc định: theo cài đặt của profile)")
    sub.add_parser("cli-logout", help="Đăng xuất Claude Code CLI của profile").add_argument("name")
    cr = sub.add_parser("cli-run", help="Chạy claude với cấu hình của profile")
    cr.add_argument("name")
    cr.add_argument("args", nargs=argparse.REMAINDER)
    w = sub.add_parser("wrapper", help="Cài/gỡ lệnh claude-<profile>")
    w.add_argument("name")
    w.add_argument("--remove", action="store_true")
    ex = sub.add_parser("export", help="Sao lưu profile ra .tar.gz")
    ex.add_argument("name")
    ex.add_argument("dest")
    ex.add_argument("--no-data", action="store_true")
    ex.add_argument("--no-cli", action="store_true")
    ex.add_argument("--with-credentials", action="store_true")
    im = sub.add_parser("import", help="Khôi phục profile từ .tar.gz")
    im.add_argument("path")
    im.add_argument("--name", default="")
    ins = sub.add_parser("install", help="Cài lệnh, mục App Menu và popup dispatcher")
    ins.add_argument("--no-dispatcher", action="store_true",
                     help="Không nhận xử lý liên kết claude:// (vẫn cập nhật nếu popup của app đang được dùng)")
    sub.add_parser("uninstall", help="Gỡ tích hợp hệ thống của app")
    se = sub.add_parser("sessions", help="Liệt kê / chép / đồng bộ session Claude Code giữa các profile")
    ss = se.add_subparsers(dest="scmd", required=True)
    sl = ss.add_parser("list", help="Liệt kê session (tab Code Desktop + CLI)")
    sl.add_argument("--profile", default="", help="Chỉ profile này ('default' = Claude gốc)")
    sl.add_argument("--kind", choices=sessions.KINDS)
    sl.add_argument("--json", action="store_true")
    sc = ss.add_parser("copy", help="Chép (fork) một session sang profile khác")
    sc.add_argument("src", help="Profile nguồn ('default' = Claude gốc)")
    sc.add_argument("session_id", help="Id session (đủ hoặc ≥ 6 ký tự đầu, xem 'sessions list')")
    sc.add_argument("dst", help="Profile đích")
    sc.add_argument("--stop-running", action="store_true", help="Đích Desktop đang mở: dừng, chép rồi mở lại")
    sc.add_argument("--force", action="store_true", help="Chép cả khi đích đã có session này")
    sy = ss.add_parser("sync", help="Chép mọi session còn thiếu sang mọi profile")
    sy.add_argument("--profiles", default="", help="Danh sách profile tham gia, cách nhau bởi dấu phẩy")
    sy.add_argument("--kind", choices=sessions.KINDS)
    sy.add_argument("--include-archived", action="store_true")
    sy.add_argument("--stop-running", action="store_true", help="Dừng profile Desktop đang mở trước khi chép")
    sy.add_argument("--dry-run", action="store_true", help="Chỉ xem trước")
    a = ap.parse_args(argv)
    pm = _pm()

    try:
        if a.cmd == "list":
            running = pm.running()
            route = pm.route_target()
            rows = []
            for p in pm.list():
                rows.append({"name": p.name, "display_name": p.display_name, "parts": p.parts,
                             "running": len(running.get(p.name, [])), "route_default": p.is_route_default,
                             "cli_dir": cli_auth.effective_config_dir(pm.s, p.name, p.meta)})
            if a.json:
                print(json.dumps({"route": route, "profiles": rows}, indent=2, ensure_ascii=False))
            else:
                print(f"claude:// → {route or '(chưa đặt)'}")
                for row in rows:
                    flag = "▶" if row["running"] else " "
                    star = "★" if row["route_default"] else " "
                    print(f" {flag}{star} {row['name']:<16} {', '.join(row['parts']):<28} CLI: {row['cli_dir']}")
        elif a.cmd == "create":
            pm.create(a.name, display_name=a.display_name, color=a.color, clone_from=a.clone_from,
                      clone_mode=a.clone_mode if a.clone_from else "empty",
                      desktop_shortcut=not a.no_desktop_shortcut, log=lambda m: print("  " + m))
            print(f"✅ Đã tạo profile '{a.name}'")
        elif a.cmd == "remove":
            plan = pm.removal_plan(a.name, keep_data=a.keep_data, remove_cli=a.remove_cli)
            if not plan:
                print(f"❌ Không tìm thấy profile '{a.name}'", file=sys.stderr)
                return 1
            print("\n".join("- " + x for x in plan))
            if not a.yes:
                if input("Xác nhận? [y/N]: ").strip().lower() != "y":
                    print("Đã hủy.")
                    return 0
            pm.remove(a.name, keep_data=a.keep_data, remove_cli=a.remove_cli, log=lambda m: print("  " + m))
            print("✅ Xong")
        elif a.cmd == "repair":
            if a.name == "default":
                print(f"✅ {integration.repair_default_desktop(pm.s)}")
            else:
                pm.repair(a.name, log=lambda m: print("  " + m))
        elif a.cmd == "rename":
            pm.rename(a.old, a.new, log=lambda m: print("  " + m))
        elif a.cmd == "route":
            desk = pm.set_route(a.target)
            print(f"✅ claude:// → {desk}")
        elif a.cmd == "launch":
            pm.launch(a.name, a.url)
        elif a.cmd == "stop":
            print(f"Đã dừng {pm.stop(a.name)} tiến trình")
        elif a.cmd == "cli-status":
            print(json.dumps(cli_auth.status(pm.s, a.name, pm.store.get(a.name)), indent=2, ensure_ascii=False))
        elif a.cmd in ("cli-login", "cli-logout", "cli-run"):
            meta = pm.store.get(a.name)
            binary = cli_auth.find_binary(pm.s)
            if not binary:
                print("❌ Không tìm thấy Claude Code CLI", file=sys.stderr)
                return 1
            if a.cmd == "cli-login":
                argv = cli_auth.login_argv(binary, meta)
            elif a.cmd == "cli-logout":
                argv = cli_auth.logout_argv(binary)
            else:
                argv = [binary, *a.args]
            d = cli_auth.config_dir(pm.s, a.name, meta)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
            extra = {}
            if a.cmd == "cli-login":
                mode = a.browser or meta["cli"].get("login_browser", "private")
                helper = browsers.write_open_helper(os.path.join(browsers.runtime_dir(), f"browser-{a.name}.sh"),
                                                    mode, meta["cli"].get("browser", ""))
                if helper:
                    extra["BROWSER"] = helper
            return subprocess.call(argv, env=cli_auth.build_env(pm.s, a.name, meta, extra=extra))
        elif a.cmd == "wrapper":
            if a.remove:
                cli_auth.remove_wrapper(pm.s, a.name)
                pm.store.update(a.name, cli={"wrapper": False})
            else:
                print(cli_auth.write_wrapper(pm.s, a.name, pm.store.get(a.name)))
                pm.store.update(a.name, cli={"wrapper": True})
        elif a.cmd == "export":
            archive.export_profile(pm, a.name, a.dest, include_data=not a.no_data, include_cli=not a.no_cli,
                                   include_credentials=a.with_credentials)
            print(f"✅ {a.dest}")
        elif a.cmd == "import":
            print(f"✅ Đã nhập profile '{archive.import_profile(pm, a.path, a.name)}'")
        elif a.cmd == "install":
            pm.ensure_launcher()
            for line in integration.install(pm.s, dispatcher=not a.no_dispatcher):
                print("  " + line)
        elif a.cmd == "uninstall":
            for line in integration.uninstall(pm.s):
                print("  " + line)
        elif a.cmd == "sessions":
            return _sessions_cmd(pm, a)
    except (ProfileError, sessions.SessionError, OSError, ValueError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    return 0


def _short(sid: str) -> str:
    return sid[:14] if sid.startswith("local_") else sid[:8]


def _sessions_cmd(pm: ProfileManager, a: argparse.Namespace) -> int:
    from .util import human_size
    kinds = (a.kind,) if getattr(a, "kind", None) else sessions.KINDS
    if a.scmd == "list":
        found = sessions.list_sessions(pm, profiles=[a.profile] if a.profile else None, kinds=kinds)
        if a.json:
            print(json.dumps([s.to_dict() for s in found], indent=2, ensure_ascii=False))
            return 0
        if not found:
            print("Không có session nào.")
        for s in found:
            flags = ("A" if s.archived else " ") + (" " if s.can_copy else "!")
            when = sessions._iso(s.updated).replace("T", " ")[:16]
            print(f"{s.kind:<7} {s.profile:<12} {_short(s.id):<14} {when:<16} {human_size(s.size):>9} {flags} {s.title}")
        if found:
            print("\nA = đã lưu trữ, ! = thiếu transcript (không chép được)")
        return 0

    ledger = sessions.Ledger()
    if a.scmd == "copy":
        src = a.src
        pool = [s for s in sessions.list_sessions(pm, kinds=sessions.KINDS)
                if s.profile in (src, sessions.cli_owner(pm, src) if src != sessions.DEFAULT else src)]
        q = a.session_id
        hits = [s for s in pool if s.id == q or s.cli_id == q]
        if not hits and len(q) >= 6:
            hits = [s for s in pool if s.id.startswith(q) or s.cli_id.startswith(q)]
        if not hits:
            print(f"❌ Không thấy session '{q}' ở profile '{src}' (xem: sessions list --profile {src})",
                  file=sys.stderr)
            return 1
        if len(hits) > 1:
            print(f"❌ '{q}' khớp {len(hits)} session — gõ thêm ký tự", file=sys.stderr)
            return 1
        sess = hits[0]
        dst = sessions.cli_owner(pm, a.dst) if sess.kind == sessions.CLI else a.dst
        if not a.force and sessions.already_in(pm, sess, dst, ledger):
            print(f"⚠ '{dst}' đã có session này (bản gốc hoặc bản sao). Dùng --force để chép thêm một bản.")
            return 1
        try:
            out = sessions.copy_session(pm, sess, dst, ledger=ledger)
        except sessions.TargetRunning as e:
            if not a.stop_running:
                print(f"❌ {e}\n   Thêm --stop-running để dừng, chép rồi mở lại.", file=sys.stderr)
                return 3
            print(f"Dừng Claude ({dst})… {sessions.stop_profile(pm, dst)} tiến trình")
            out = sessions.copy_session(pm, sess, dst, ledger=ledger)
            pm.launch(dst)
            print(f"Đã mở lại Claude ({dst})")
        print(f"✅ Đã chép '{out.title}' → {dst} ({_short(out.id)})")
        if out.kind == sessions.DESKTOP and not sessions.is_running(pm, dst):
            print(f"   Mở Claude Desktop của '{dst}' → tab Code để tiếp tục.")
        elif out.kind == sessions.CLI:
            print(f"   Tiếp tục: claude --resume {out.id}  (với cấu hình CLI của '{dst}')")
        return 0

    # sync
    profiles = [p.strip() for p in a.profiles.split(",") if p.strip()] or None
    plan = sessions.plan_sync(pm, ledger=ledger, profiles=profiles, kinds=kinds,
                              include_archived=a.include_archived, stop_running=a.stop_running)
    print(f"Sẽ chép {len(plan.items)} session (~{human_size(plan.total_bytes)})")
    for it in plan.items:
        print(f"  [{it.session.kind}] {it.session.title[:60]}  {it.session.profile} → {it.dst}")
    if plan.skipped_running:
        print(f"Bỏ qua (Claude Desktop đang mở): {', '.join(plan.skipped_running)} — thêm --stop-running")
    if plan.unready:
        print(f"Bỏ qua (chưa từng mở tab Code): {', '.join(plan.unready)}")
    if plan.to_stop:
        print(f"Sẽ dừng rồi mở lại: {', '.join(plan.to_stop)}")
    if a.dry_run or not plan.items:
        return 0
    for p in plan.to_stop:
        sessions.stop_profile(pm, p)

    def progress(i: int, n: int, item) -> None:
        if item is not None:
            print(f"  ({i + 1}/{n}) {item.session.title[:50]} → {item.dst}", flush=True)

    ok, errors = sessions.run_sync(pm, plan, ledger=ledger, progress=progress)
    for p in plan.to_stop:
        pm.launch(p)
    print(f"✅ Đã chép {len(ok)}/{len(plan.items)} session")
    for it, err in errors:
        print(f"  ❌ {it.session.title[:50]} → {it.dst}: {err}", file=sys.stderr)
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-V", "--version"):
        print(f"{APP_NAME} {VERSION}")
        return 0
    if argv and argv[0] in COMMANDS | {"-h", "--help"}:
        return run_cli(argv)
    if argv and argv[0] == "--dispatch":
        from .ui.dispatcher import run_dispatcher
        return run_dispatcher(argv[1] if len(argv) > 1 else "")
    from .ui.app import run_app
    return run_app(argv)


if __name__ == "__main__":
    sys.exit(main())
