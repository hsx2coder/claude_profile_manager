"""Cài đặt tích hợp hệ thống: lệnh chạy app, mục App Menu, popup dispatcher claude://.

App có thể chạy theo 3 kiểu cài đặt (install_kind()):
  * "source"  — chạy thẳng từ thư mục mã nguồn (python3 -m src).
  * "zipapp"  — chạy từ file binary .pyz do build.sh tạo (cài kiểu --user).
  * "system"  — cài bằng gói rpm/deb; launcher /usr/bin/claude-profile-manager đặt biến
                CLAUDE_PM_LAUNCHER. Khi đó lệnh, mục App Menu và icon thuộc về gói hệ thống,
                tích hợp theo user chỉ còn popup dispatcher claude://.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
import zipfile
from pathlib import Path

from . import APP_ID, APP_NAME, icons
from .config import Settings, atomic_write_text
from .util import desktop_exec_quote, refresh_desktop_caches

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(PACKAGE_DIR)
APP_DESKTOP_NAME = f"{APP_ID}.desktop"
DISPATCH_MARKER = "X-Claude-Profile-Manager-Dispatcher=true"
APP_MARKER = "X-Claude-Profile-Manager-App=true"
COMMAND_MARKER = "# Managed by Claude Profile Manager"
ICON_FILE = "claude-profile-manager.svg"
LAUNCHER_ENV = "CLAUDE_PM_LAUNCHER"

# Đọc một lần rồi bỏ khỏi môi trường để không lọt sang Claude Desktop / Claude Code con.
LAUNCHER = os.environ.pop(LAUNCHER_ENV, "")


# ---- nhận diện kiểu cài đặt ------------------------------------------------
def system_launcher(settings: Settings | None = None) -> str:
    """Đường dẫn launcher của gói hệ thống, hoặc "" nếu không chạy từ gói."""
    p = LAUNCHER
    if not p or not os.path.isabs(p) or not os.access(p, os.X_OK):
        return ""
    if settings and os.path.realpath(p) == os.path.realpath(user_command_path(settings)):
        return ""  # tránh vòng lặp lệnh tự gọi chính nó
    return p


def zipapp_path() -> str:
    return PROJECT_DIR if zipfile.is_zipfile(PROJECT_DIR) else ""


def install_kind(settings: Settings | None = None) -> str:
    if system_launcher(settings):
        return "system"
    return "zipapp" if zipapp_path() else "source"


def system_prefix(settings: Settings | None = None) -> str:
    """/usr cho launcher /usr/bin/claude-profile-manager."""
    lau = system_launcher(settings)
    return os.path.dirname(os.path.dirname(lau)) if lau else ""


# ---- lệnh chạy app ---------------------------------------------------------
def user_command_path(settings: Settings) -> str:
    return os.path.join(settings.wrapper_dir, "claude-profile-manager")


def app_command_path(settings: Settings) -> str:
    """Lệnh mà mục App Menu và dispatcher gọi tới."""
    return system_launcher(settings) or user_command_path(settings)


def app_command_script() -> str:
    py = shlex.quote(sys.executable or "/usr/bin/python3")
    pyz = zipapp_path()
    if pyz:
        run = f'exec {py} {shlex.quote(pyz)} "$@"\n'
    else:
        run = (f"export PYTHONPATH={shlex.quote(PROJECT_DIR)}${{PYTHONPATH:+:$PYTHONPATH}}\n"
               f'exec {py} -m src "$@"\n')
    return f"#!/usr/bin/env bash\n{COMMAND_MARKER}\n{run}"


def _is_managed_file(path: str, marker: str) -> bool:
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return marker in fh.read(4096)
    except OSError:
        return False


# ---- icon --------------------------------------------------------------------
def icon_bytes() -> bytes | None:
    """SVG của app, đọc được cả khi chạy từ thư mục mã nguồn lẫn từ file .pyz."""
    pyz = zipapp_path()
    if pyz:
        try:
            with zipfile.ZipFile(pyz) as zf:
                return zf.read(f"data/{ICON_FILE}")
        except (OSError, KeyError, zipfile.BadZipFile):
            return None
    try:
        with open(os.path.join(PROJECT_DIR, "data", ICON_FILE), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def user_icon_path(settings: Settings) -> str:
    return os.path.join(settings.icon_theme_dir, "scalable", "apps", f"{APP_ID}.svg")


def app_icon_path() -> str:
    """File icon có thật trên đĩa (chế độ mã nguồn / gói hệ thống); "" nếu chỉ có trong .pyz."""
    p = os.path.join(PROJECT_DIR, "data", ICON_FILE)
    return p if os.path.isfile(p) else ""


# ---- .desktop ----------------------------------------------------------------
def app_desktop_entry(settings: Settings) -> str:
    cmd = desktop_exec_quote(app_command_path(settings))
    return (
        "[Desktop Entry]\n"
        f"Name={APP_NAME}\n"
        "Comment=Tạo, clone và quản lý các profile Claude Desktop & Claude Code CLI\n"
        "Keywords=Claude;Profile;Account;AI;CLI;\n"
        f"Exec={cmd}\n"
        f"Icon={APP_ID}\n"
        "Type=Application\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupNotify=true\n"
        f"StartupWMClass={APP_ID}\n"
        f"{APP_MARKER}\n"
    )


def dispatcher_entry(settings: Settings) -> str:
    cmd = desktop_exec_quote(app_command_path(settings))
    return (
        "[Desktop Entry]\n"
        "Name=Claude Login Dispatcher\n"
        "Comment=Chọn profile Claude nhận liên kết đăng nhập claude://\n"
        f"Exec={cmd} --dispatch %u\n"
        f"Icon={APP_ID}\n"
        "Type=Application\n"
        "Terminal=false\n"
        "NoDisplay=true\n"
        "MimeType=x-scheme-handler/claude;\n"
        "StartupNotify=true\n"
        f"{DISPATCH_MARKER}\n"
    )


def _new_default_desktop(settings: Settings) -> str:
    binary = shutil.which(os.path.expanduser(settings.claude_desktop_bin))
    if not binary:
        raise FileNotFoundError(f"Không tìm thấy Claude Desktop: {settings.claude_desktop_bin}")
    binary = os.path.abspath(binary)
    cmd = desktop_exec_quote(binary)
    actions = (
        ("NewChat", "New Chat", "claude://claude.ai/new?surface=chat&source=desktop_action"),
        ("NewCode", "New Claude Code Session", "claude://code/new?source=desktop_action"),
        ("ContinueLast", "Continue Last Claude Code Session", "claude://code/continue?session=last&source=desktop_action"),
        ("NeedsInput", "Sessions Waiting for You", "claude://code/needs-input?source=desktop_action"),
    )
    lines = [
        "[Desktop Entry]",
        "Name=Claude",
        f"Exec={cmd} %U",
        f"TryExec={binary}",
        "Type=Application",
        "Terminal=false",
        "StartupNotify=true",
        f"StartupWMClass={Path(settings.default_desktop_file).stem}",
        "Categories=Utility;",
        "MimeType=x-scheme-handler/claude;",
        "Actions=" + "".join(f"{action};" for action, _, _ in actions),
    ]
    for action, label, url in actions:
        lines.extend(("", f"[Desktop Action {action}]", f"Name={label}", f'Exec={cmd} "{url}"'))
    return "\n".join(lines) + "\n"


def _set_default_desktop_icon(entry: str, icon_path: Path) -> str:
    main_group = re.search(r"(?ms)^\[Desktop Entry\]\n.*?(?=^\[|\Z)", entry)
    if main_group is None:
        raise ValueError("Mục Claude gốc thiếu nhóm [Desktop Entry]")

    # Claude may remove its generated entries when refreshing launcher actions.
    group = re.sub(r"(?m)^X-Claude-Generated=[^\n]*\n?", "", main_group[0])
    icon = f"Icon={icon_path}"
    group, count = re.subn(r"(?m)^Icon=[^\n]*", lambda _: icon, group, count=1)
    if not count:
        group = group.replace("[Desktop Entry]\n", f"[Desktop Entry]\n{icon}\n", 1)
    return entry[:main_group.start()] + group + entry[main_group.end():]


def repair_default_desktop(settings: Settings) -> Path:
    """Restore the default Claude App Menu entry and assign a normalized icon."""
    name = settings.default_desktop_file
    if Path(name).name != name or not name.endswith(".desktop") or name in (APP_DESKTOP_NAME, settings.dispatcher_desktop):
        raise ValueError(f"Tên mục App Menu của Claude gốc không hợp lệ: {name!r}")

    destination = Path(settings.app_dir) / name
    if destination.is_file():
        entry = destination.read_text(encoding="utf-8")
    else:
        data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(os.pathsep)
        candidates = (Path(directory) / "applications" / name for directory in data_dirs if directory)
        template = next((path for path in candidates if path.is_file()), None)
        entry = template.read_text(encoding="utf-8") if template else _new_default_desktop(settings)

    icon_path = Path(settings.icon_dir).absolute() / f"{destination.stem}-cpm.png"
    updated = _set_default_desktop_icon(entry, icon_path)
    icons.save_png(icons.load_desktop_icon(settings.resolved_base_icon), icon_path)
    if not destination.is_file() or destination.is_symlink() or updated != entry:
        atomic_write_text(destination, updated)
    refresh_desktop_caches(settings.app_dir, settings.icon_theme_dir)
    return destination


def user_menu_path(settings: Settings) -> str:
    return os.path.join(settings.app_dir, APP_DESKTOP_NAME)


def _user_menu_is_ours(settings: Settings) -> bool:
    p = user_menu_path(settings)
    if _is_managed_file(p, APP_MARKER):
        return True
    # bản 1.0.0 chưa có marker: nhận theo Exec trỏ tới lệnh của app
    return _is_managed_file(p, f"Exec={desktop_exec_quote(user_command_path(settings))}\n")


def system_menu_path(settings: Settings) -> str:
    pre = system_prefix(settings)
    return os.path.join(pre, "share", "applications", APP_DESKTOP_NAME) if pre else ""


def dispatcher_path(settings: Settings) -> str:
    return os.path.join(settings.app_dir, settings.dispatcher_desktop)


def dispatcher_is_ours(settings: Settings) -> bool:
    p = dispatcher_path(settings)
    try:
        with open(p, encoding="utf-8") as fh:
            return DISPATCH_MARKER in fh.read()
    except OSError:
        return False


# ---- cài / gỡ ------------------------------------------------------------------
def status(settings: Settings) -> dict[str, bool]:
    sysmenu = system_menu_path(settings)
    return {
        "command": os.path.exists(app_command_path(settings)),
        "menu": os.path.exists(user_menu_path(settings)) or bool(sysmenu and os.path.exists(sysmenu)),
        "dispatcher": dispatcher_is_ours(settings),
        "launcher": os.path.exists(settings.launcher),
    }


def _remove_if_managed(path: str, marker: str, done: list[str], why: str) -> None:
    if _is_managed_file(path, marker):
        os.remove(path)
        done.append(f"Đã xóa {path} ({why})")


def install(settings: Settings, *, dispatcher: bool = True) -> list[str]:
    done: list[str] = []
    if install_kind(settings) == "system":
        # Gói hệ thống đã có lệnh, App Menu và icon; dọn bản cài theo user cũ để không che mất bản hệ thống.
        _remove_if_managed(user_command_path(settings), COMMAND_MARKER, done, "đã có bản cài hệ thống")
        if _user_menu_is_ours(settings):
            os.remove(user_menu_path(settings))
            done.append(f"Đã xóa {user_menu_path(settings)} (dùng mục App Menu của gói)")
        _remove_if_managed(user_icon_path(settings), "<svg", done, "dùng icon của gói")
        done.append(f"Lệnh: {app_command_path(settings)} (gói hệ thống)")
    else:
        cmd = user_command_path(settings)
        if os.path.exists(cmd) and not _is_managed_file(cmd, COMMAND_MARKER):
            raise OSError(f"{cmd} đã tồn tại và không do app quản lý — không ghi đè")
        atomic_write_text(cmd, app_command_script(), mode=0o755)
        done.append(f"Lệnh: {cmd}")
        data = icon_bytes()
        if data:
            ip = user_icon_path(settings)
            os.makedirs(os.path.dirname(ip), exist_ok=True)
            with open(ip + ".tmp", "wb") as fh:
                fh.write(data)
            os.replace(ip + ".tmp", ip)
            done.append(f"Icon: {ip}")
        menu = user_menu_path(settings)
        atomic_write_text(menu, app_desktop_entry(settings), mode=0o644)
        done.append(f"App Menu: {menu}")
    # Popup đang là của app thì luôn ghi lại để Exec trỏ đúng lệnh hiện tại (kể cả khi dispatcher=False).
    if dispatcher or dispatcher_is_ours(settings):
        p = dispatcher_path(settings)
        if os.path.exists(p) and not dispatcher_is_ours(settings):
            bak = p + ".bak"
            if not os.path.exists(bak):
                shutil.copy2(p, bak)
                done.append(f"Đã sao lưu dispatcher cũ: {bak}")
        atomic_write_text(p, dispatcher_entry(settings), mode=0o644)
        done.append(f"Popup dispatcher: {p}")
    refresh_desktop_caches(settings.app_dir, settings.icon_theme_dir)
    return done


def restore_legacy_dispatcher(settings: Settings) -> bool:
    p = dispatcher_path(settings)
    bak = p + ".bak"
    if os.path.exists(bak):
        shutil.copy2(bak, p)
        refresh_desktop_caches(settings.app_dir, settings.icon_theme_dir)
        return True
    return False


def uninstall(settings: Settings) -> list[str]:
    done: list[str] = []
    _remove_if_managed(user_command_path(settings), COMMAND_MARKER, done, "lệnh của app")
    if _user_menu_is_ours(settings):
        os.remove(user_menu_path(settings))
        done.append(f"Đã xóa {user_menu_path(settings)}")
    _remove_if_managed(user_icon_path(settings), "<svg", done, "icon của app")
    if dispatcher_is_ours(settings):
        if restore_legacy_dispatcher(settings):
            done.append("Đã khôi phục dispatcher Zenity cũ")
        else:
            os.remove(dispatcher_path(settings))
            done.append("Đã xóa popup dispatcher")
    refresh_desktop_caches(settings.app_dir, settings.icon_theme_dir)
    return done
