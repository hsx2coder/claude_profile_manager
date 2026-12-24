"""Tiện ích chung: môi trường sạch, thông báo, đo dung lượng, mở thư mục."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# Biến môi trường của phiên Claude Code/Desktop đang chạy app này; không được rò sang tiến trình con.
_HOST_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PREVIEW_")
_HOST_ENV_NAMES = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CONFIG_DIR", "CLAUDE_PROFILE_MANAGER_PROFILE"}


def clean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key in _HOST_ENV_NAMES or key.startswith(_HOST_ENV_PREFIXES):
            env.pop(key, None)
    return env


def stripped_env_names(base: dict[str, str] | None = None) -> list[str]:
    env = os.environ if base is None else base
    return sorted(k for k in env if k in _HOST_ENV_NAMES or k.startswith(_HOST_ENV_PREFIXES))


def notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "-a", "Claude Profile Manager", title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass


def open_path(path: str) -> None:
    subprocess.Popen(
        ["xdg-open", path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=clean_env(),
    )


def dir_size(path: str) -> int:
    total = 0
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
                total += st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
            except OSError:
                pass
    return total


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def refresh_desktop_caches(app_dir: str, icon_theme_dir: str) -> None:
    if shutil.which("update-desktop-database") and os.path.isdir(app_dir):
        subprocess.run(["update-desktop-database", app_dir], capture_output=True, check=False)
    if shutil.which("gtk-update-icon-cache") and os.path.isdir(icon_theme_dir):
        subprocess.run(["gtk-update-icon-cache", "-f", "-t", icon_theme_dir], capture_output=True, check=False)


def mark_trusted(path: str) -> None:
    if shutil.which("gio"):
        subprocess.run(["gio", "set", path, "metadata::trusted", "true"], capture_output=True, check=False)


def shell_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def desktop_exec_quote(arg: str) -> str:
    """Quote một đối số cho dòng Exec= theo Desktop Entry Spec."""
    arg = arg.replace("%", "%%")  # ký tự % literal phải nhân đôi (tránh nhầm field code)
    if arg and all(c.isalnum() or c in "-_./=:,@+%" for c in arg):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def ensure_dir(path: str | Path, mode: int = 0o755) -> None:
    Path(path).mkdir(parents=True, exist_ok=True, mode=mode)
