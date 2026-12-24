"""Giữ route claude:// sau khi mở một profile.

Khi khởi động, Claude Desktop gọi setAsDefaultProtocolClient("claude") (thấy trong app.asar); với shim appid,
tên desktop là claude-<profile>.desktop nên việc mở một profile có thể chiếm luôn liên kết đăng nhập. Tiến trình
canh nhỏ này theo dõi mimeapps.list trong vài chục giây sau khi mở và đặt lại route cũ nếu nó bị đổi sang
chính profile vừa mở. Đổi route sang đích khác (người dùng tự đổi) được tôn trọng.

  python3 -m src.route_guard <mimeapps> <route-trước> <desktop-vừa-mở> <giây> [known...]
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

from . import mimeapps


def watch(mimeapps_path: str, before: str, launched: str, known: list[str], seconds: float,
          interval: float = 1.0) -> bool:
    """Trả về True nếu đã khôi phục route ít nhất một lần."""
    restored = False
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(interval)
        try:
            cur = mimeapps.get_default(mimeapps_path)
            if cur == launched and before and before != launched:
                mimeapps.set_default(mimeapps_path, before, known)
                restored = True
            elif cur and cur != launched:
                before = cur  # người dùng (hoặc app) chủ động đổi sang đích khác → coi đó là route mới
        except OSError:
            pass
    return restored


def spawn(settings, before: str, launched: str, known: list[str]) -> subprocess.Popen | None:
    """Chạy watch() trong tiến trình tách rời (sống tiếp khi lệnh CLI / popup đã thoát)."""
    seconds = int(getattr(settings, "route_guard_seconds", 0) or 0)
    if seconds <= 0 or not before or before == launched:
        return None
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)  # chạy được cả từ zipapp / gói hệ thống
    argv = [sys.executable, "-m", "src.route_guard", settings.mimeapps, before, launched,
            str(seconds), *known]
    try:
        return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, cwd="/")
    except OSError:
        return None


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    path, before, launched, seconds, *known = argv
    watch(path, before, launched, known, float(seconds))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
