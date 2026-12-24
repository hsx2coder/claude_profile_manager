"""Mở lệnh trong terminal ngoài (khi không dùng terminal nhúng)."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess

from .util import clean_env

# (tên, cách ghép argv)
TERMINALS: list[tuple[str, list[str]]] = [
    ("ptyxis", ["ptyxis", "--new-window", "--"]),
    ("gnome-terminal", ["gnome-terminal", "--"]),
    ("kgx", ["kgx", "-e"]),
    ("konsole", ["konsole", "-e"]),
    ("kitty", ["kitty"]),
    ("alacritty", ["alacritty", "-e"]),
    ("foot", ["foot"]),
    ("wezterm", ["wezterm", "start", "--"]),
    ("xterm", ["xterm", "-e"]),
]


def available() -> list[str]:
    return [n for n, _ in TERMINALS if shutil.which(n)]


def run(argv: list[str], *, preferred: str = "", cwd: str = "", hold: bool = True) -> str:
    """Chạy argv trong terminal ngoài. Trả về tên terminal đã dùng."""
    order = [t for t in TERMINALS if t[0] == preferred] + [t for t in TERMINALS if t[0] != preferred]
    inner = argv
    if hold:
        script = shlex.join(argv) + '; code=$?; echo; read -r -p "[Xong, mã thoát $code] Nhấn Enter để đóng..." _'
        inner = ["bash", "-lc", script]
    for name, prefix in order:
        if shutil.which(name):
            subprocess.Popen(prefix + inner, cwd=cwd or os.path.expanduser("~"), env=clean_env(),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return name
    raise FileNotFoundError("Không tìm thấy terminal nào (ptyxis, gnome-terminal, kgx, konsole, xterm...)")
