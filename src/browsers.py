"""Mở trang đăng nhập Claude Code CLI bằng trình duyệt mong muốn (thường hoặc cửa sổ riêng tư).

`claude auth login` mở trang OAuth bằng lệnh trong biến BROWSER (nếu có), không thì xdg-open.
App đặt BROWSER trỏ tới một script nhỏ để tự quyết định mở ở đâu: cửa sổ riêng tư giúp chọn đúng
tài khoản khi trình duyệt chính đang đăng nhập claude.ai bằng tài khoản khác.
"""
from __future__ import annotations

import dataclasses
import os
import shlex
import shutil
import subprocess

from .config import atomic_write_text

LOGIN_BROWSER_MODES = {
    "private": "Cửa sổ riêng tư",
    "default": "Trình duyệt mặc định",
    "manual": "Không tự mở — tôi tự sao chép liên kết",
}

# (tên lệnh hoặc flatpak id, tên hiển thị, cờ mở cửa sổ riêng tư)
_FIREFOX = "--private-window"
_CHROME = "--incognito"
KNOWN: list[tuple[str, str, str]] = [
    ("firefox", "Firefox", _FIREFOX),
    ("org.mozilla.firefox", "Firefox (Flatpak)", _FIREFOX),
    ("librewolf", "LibreWolf", _FIREFOX),
    ("io.gitlab.librewolf-community", "LibreWolf (Flatpak)", _FIREFOX),
    ("zen-browser", "Zen", _FIREFOX),
    ("app.zen_browser.zen", "Zen (Flatpak)", _FIREFOX),
    ("google-chrome-stable", "Google Chrome", _CHROME),
    ("google-chrome", "Google Chrome", _CHROME),
    ("com.google.Chrome", "Google Chrome (Flatpak)", _CHROME),
    ("chromium-browser", "Chromium", _CHROME),
    ("chromium", "Chromium", _CHROME),
    ("org.chromium.Chromium", "Chromium (Flatpak)", _CHROME),
    ("brave-browser", "Brave", _CHROME),
    ("com.brave.Browser", "Brave (Flatpak)", _CHROME),
    ("microsoft-edge-stable", "Microsoft Edge", "--inprivate"),
    ("microsoft-edge", "Microsoft Edge", "--inprivate"),
    ("com.microsoft.Edge", "Microsoft Edge (Flatpak)", "--inprivate"),
    ("vivaldi-stable", "Vivaldi", _CHROME),
    ("vivaldi", "Vivaldi", _CHROME),
    ("opera", "Opera", "--private"),
]


@dataclasses.dataclass(frozen=True)
class Browser:
    id: str          # tên lệnh hoặc flatpak id
    name: str
    private_flag: str
    flatpak: bool

    def argv(self, url: str, private: bool) -> list[str]:
        base = ["flatpak", "run", self.id] if self.flatpak else [shutil.which(self.id) or self.id]
        return base + ([self.private_flag] if private else []) + [url]


def _flatpak_apps() -> set[str]:
    if not shutil.which("flatpak"):
        return set()
    try:
        r = subprocess.run(["flatpak", "list", "--app", "--columns=application"], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {ln.strip() for ln in r.stdout.splitlines() if ln.strip()}


def detect() -> list[Browser]:
    """Trình duyệt đã cài hỗ trợ cửa sổ riêng tư (bỏ trùng tên hiển thị, ưu tiên bản hệ thống)."""
    flat = _flatpak_apps()
    out: list[Browser] = []
    names: set[str] = set()
    for bid, name, flag in KNOWN:
        is_flat = "." in bid
        present = bid in flat if is_flat else bool(shutil.which(bid))
        if present and name not in names:
            out.append(Browser(bid, name, flag, is_flat))
            names.add(name)
    return out


def default_browser_desktop() -> str:
    for cmd in (["xdg-settings", "get", "default-web-browser"], ["xdg-mime", "query", "default", "x-scheme-handler/https"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        v = r.stdout.strip()
        if v.endswith(".desktop"):
            return v
    return ""


def default_browser(found: list[Browser] | None = None) -> Browser | None:
    """Trình duyệt mặc định nếu nhận ra được, không thì trình duyệt đầu tiên tìm thấy."""
    found = detect() if found is None else found
    desk = default_browser_desktop().removesuffix(".desktop").lower()
    if desk:
        for b in found:
            key = b.id.lower()
            if desk == key or desk.startswith(key) or key.startswith(desk) \
                    or desk.split(".")[-1] in key.replace("-", " ").split() + [key]:
                return b
    return found[0] if found else None


def resolve(browser_id: str, found: list[Browser] | None = None) -> Browser | None:
    found = detect() if found is None else found
    if browser_id:
        for b in found:
            if b.id == browser_id:
                return b
    return default_browser(found)


def open_argv(url: str, mode: str, browser_id: str = "", found: list[Browser] | None = None) -> list[str] | None:
    """Lệnh mở url theo chế độ; None = không mở (manual)."""
    if mode == "manual":
        return None
    if mode == "private":
        b = resolve(browser_id, found)
        if b:
            return b.argv(url, private=True)
    elif browser_id:
        b = resolve(browser_id, found)
        if b and b.id == browser_id:
            return b.argv(url, private=False)
    return ["xdg-open", url]


def open_url(url: str, mode: str, browser_id: str = "", env: dict[str, str] | None = None) -> list[str] | None:
    argv = open_argv(url, mode, browser_id)
    if argv:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, env=env)
    return argv


def write_record_helper(path: str, url_file: str) -> str:
    """Script dùng làm BROWSER: chỉ ghi URL ra url_file (app tự mở theo lựa chọn của người dùng)."""
    tmp = url_file + ".tmp"
    atomic_write_text(path, "#!/bin/sh\n# Claude Profile Manager: nhận liên kết đăng nhập từ claude auth login\n"
                            f"printf '%s\\n' \"$1\" > {shlex.quote(tmp)} && mv -f {shlex.quote(tmp)} "
                            f"{shlex.quote(url_file)}\n", mode=0o700)
    return path


def write_open_helper(path: str, mode: str, browser_id: str = "") -> str | None:
    """Script dùng làm BROWSER cho lệnh dòng lệnh: mở trực tiếp theo chế độ. None = dùng mặc định."""
    if mode == "default" and not browser_id:
        return None
    argv = open_argv("__URL__", mode, browser_id)
    if argv is None:
        body = 'echo "Mở liên kết này trong trình duyệt: $1" >&2\n'
    else:
        body = "exec " + " ".join('"$1"' if a == "__URL__" else shlex.quote(a) for a in argv) + "\n"
    atomic_write_text(path, "#!/bin/sh\n" + body, mode=0o700)
    return path


def runtime_dir() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.join("/tmp", f"claude-pm-{os.getuid()}")
    d = os.path.join(base, "claude-profile-manager")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d
