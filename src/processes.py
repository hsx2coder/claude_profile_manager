"""Phát hiện / dừng tiến trình Claude Desktop (và Claude Code đi kèm) của một profile."""
from __future__ import annotations

import os
import signal
import time


def _cmdline(pid: int) -> list[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    args = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
    # Electron/Chromium ghi đè tiêu đề tiến trình: cmdline thành MỘT chuỗi nối bằng dấu cách
    # ("/usr/lib/claude-desktop/claude-desktop --user-data-dir=... --type=renderer ...").
    if len(args) == 1 and " --" in args[0]:
        args = args[0].split(" ")
    return args


PROFILE_ENV = b"CLAUDE_PROFILE_MANAGER_PROFILE="  # = cli_auth.PROFILE_ENV


def _launched_by_manager(pid: int) -> bool:
    """Phiên CLI do app/wrapper mở (có biến đánh dấu) — không phải tiến trình của Claude Desktop."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            env = fh.read()
    except OSError:
        return False
    return any(item.startswith(PROFILE_ENV) for item in env.split(b"\0"))


def _matches_pid(pid: int, args: list[str], data_dir: str) -> bool:
    if not _matches(args, data_dir):
        return False
    # Chỉ khớp theo argv[0] (binary nằm trong data dir) → loại phiên CLI do app mở.
    if _matches_flags(args, data_dir):
        return True
    return not _launched_by_manager(pid)


def _matches_flags(args: list[str], data_dir: str) -> bool:
    d = data_dir.rstrip("/")
    for a in args:
        for key in ("--user-data-dir=", "--database="):
            if a.startswith(key):
                v = a[len(key):].rstrip("/")
                if v == d or v.startswith(d + "/"):
                    return True
        if "database=" in a and (f"database={d}/" in a or a.endswith(f"database={d}")):
            return True
    return False


def _matches(args: list[str], data_dir: str) -> bool:
    d = data_dir.rstrip("/")
    for a in args:
        for key in ("--user-data-dir=", "--database="):
            if a.startswith(key):
                v = a[len(key):].rstrip("/")
                if v == d or v.startswith(d + "/"):
                    return True
        if "database=" in a and (f"database={d}/" in a or a.endswith(f"database={d}")):
            return True
    # binary Claude Code đi kèm nằm trong thư mục dữ liệu của profile
    return bool(args) and args[0].startswith(d + "/")


def find_pids(data_dir: str) -> list[int]:
    me = os.getpid()
    pids: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for e in entries:
        if not e.isdigit():
            continue
        pid = int(e)
        if pid == me:
            continue
        args = _cmdline(pid)
        if args and _matches_pid(pid, args, data_dir):
            pids.append(pid)
    return sorted(pids)


def scan_running(data_dirs: dict[str, str]) -> dict[str, list[int]]:
    """Quét /proc một lần cho nhiều profile. data_dirs: name -> data_dir."""
    result: dict[str, list[int]] = {n: [] for n in data_dirs}
    me = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return result
    for e in entries:
        if not e.isdigit() or int(e) == me:
            continue
        args = _cmdline(int(e))
        if not args:
            continue
        for name, d in data_dirs.items():
            if _matches_pid(int(e), args, d):
                result[name].append(int(e))
                break
    return result


def find_default_pids(desktop_bin: str) -> list[int]:
    """Tiến trình chính của Claude gốc (không --user-data-dir): exe là binary Claude Desktop và không phải
    tiến trình con Chromium (--type=…). Con zygote của profile khác cũng thiếu --user-data-dir nên phải loại."""
    target = os.path.realpath(desktop_bin)
    me = os.getpid()
    pids: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for e in entries:
        if not e.isdigit() or int(e) == me:
            continue
        try:
            exe = os.readlink(f"/proc/{e}/exe")
        except OSError:
            continue
        if exe != target:
            continue
        args = _cmdline(int(e))
        if any(a.startswith(("--user-data-dir=", "--type=")) for a in args):
            continue
        pids.append(int(e))
    return sorted(pids)


def _terminate(find, timeout: float) -> int:
    pids = find()
    if not pids:
        return 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not find():
            return len(pids)
        time.sleep(0.2)
    for pid in find():
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    time.sleep(0.3)
    return len(pids)


def stop(data_dir: str, timeout: float = 3.0) -> int:
    """SIGTERM rồi SIGKILL nếu còn sống. Trả về số tiến trình ban đầu."""
    return _terminate(lambda: find_pids(data_dir), timeout)


def stop_default(desktop_bin: str, timeout: float = 5.0) -> int:
    """Dừng Claude gốc (tiến trình chính; Electron tự đóng các tiến trình con)."""
    return _terminate(lambda: find_default_pids(desktop_bin), timeout)
