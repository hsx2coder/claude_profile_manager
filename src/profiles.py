"""Quản lý vòng đời profile Claude Desktop: dò tìm, tạo, clone, sửa, đổi tên, xóa, chạy, dừng.

Tương thích với cấu trúc do các script cũ tạo ra:
  <dummy_root>/<name>/                 user-data-dir của Electron
  <app_dir>/claude-<name>.desktop      mục App Menu
  <desktop_dir>/claude-<name>.desktop  shortcut ngoài Desktop
  <icon_dir>/claude-<name>.png         icon có huy hiệu
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from . import icons, mimeapps, processes, route_guard
from .config import MetaStore, Settings, atomic_write_text
from .util import clean_env, desktop_exec_quote, mark_trusted, refresh_desktop_caches

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LAUNCHER_MARKER = "# Managed by Claude Profile Manager"
# Tên hệ thống + tên trùng lệnh có sẵn trong ~/.local/bin (claude-<name> dùng cho wrapper CLI).
RESERVED = {"default", "claude", "popup", "chooser", "prompt", "auth-dispatcher", "profile-manager",
            "profile-launch", "desktop", "desktop-update", "code", "cli"}

# Thư mục/tệp bỏ qua khi clone "đầy đủ": cache, khoá singleton, log, binary CLI tải lại được.
CLONE_EXCLUDES = {
    "Cache", "Code Cache", "GPUCache", "GPUPersistentCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "Shared Dictionary", "Crashpad", "logs", "sentry",
    "SingletonCookie", "SingletonLock", "SingletonSocket", "claude-code", "claude-code-vm",
    "claude-code-spare", "blob_storage", "Service Worker",
}
# Clone "chỉ cấu hình": không chứa token đăng nhập.
CONFIG_ONLY_ITEMS = ("claude_desktop_config.json", "Claude Extensions", "Claude Extensions Settings")

CLONE_MODES = ("empty", "config", "full")


class ProfileError(Exception):
    pass


REMOVED_DIR = ".removed"  # <dummy_root>/.removed/<name>-<thời điểm>: dữ liệu giữ lại khi xóa profile


def _is_profile_desktop(path: str) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(8192)
    except OSError:
        return False
    return "claude-profile-launch" in head or "X-Claude-Profile=" in head


def normalize_name(raw: str) -> str:
    return (raw or "").strip().lower()


def validate_name(name: str) -> str | None:
    """Trả về thông báo lỗi, hoặc None nếu hợp lệ."""
    if not name:
        return "Tên profile không được để trống."
    if not NAME_RE.match(name):
        return ("Chỉ dùng chữ thường a-z, số 0-9, '-' hoặc '_', tối đa 32 ký tự "
                "và bắt đầu bằng chữ/số.")
    if name in RESERVED:
        return f"Tên '{name}' trùng tên hệ thống, hãy chọn tên khác."
    return None


@dataclasses.dataclass
class Profile:
    name: str
    data_dir: str
    app_desktop: str
    user_desktop: str
    icon_path: str
    has_data: bool
    has_app_desktop: bool
    has_user_desktop: bool
    has_icon: bool
    is_route_default: bool
    in_route_added: bool
    meta: dict

    @property
    def desktop_basename(self) -> str:
        return f"claude-{self.name}.desktop"

    @property
    def display_name(self) -> str:
        return self.meta.get("display_name") or self.name

    @property
    def parts(self) -> list[str]:
        p = []
        if self.has_data:
            p.append("data")
        if self.has_user_desktop:
            p.append("desktop")
        if self.has_app_desktop:
            p.append("menu")
        if self.has_icon:
            p.append("icon")
        return p or ["mimeapps"]

    @property
    def is_complete(self) -> bool:
        return self.has_data and self.has_app_desktop and self.has_icon


Log = Callable[[str], None]


def _noop(_: str) -> None:
    pass


class ProfileManager:
    def __init__(self, settings: Settings, store: MetaStore) -> None:
        self.s = settings
        self.store = store
        self._guards: list = []  # tiến trình route_guard đang canh route claude://

    # ---- đường dẫn ----------------------------------------------------
    def data_dir(self, name: str) -> str:
        return os.path.join(self.s.dummy_root, name)

    def app_desktop(self, name: str) -> str:
        return os.path.join(self.s.app_dir, f"claude-{name}.desktop")

    def user_desktop(self, name: str) -> str:
        return os.path.join(self.s.desktop_dir, f"claude-{name}.desktop")

    def icon_path(self, name: str) -> str:
        return os.path.join(self.s.icon_dir, f"claude-{name}.png")

    # ---- dò tìm --------------------------------------------------------
    def discover(self) -> list[str]:
        found: set[str] = set()
        if os.path.isdir(self.s.dummy_root):
            for e in os.listdir(self.s.dummy_root):
                if os.path.isdir(os.path.join(self.s.dummy_root, e)):
                    found.add(e)
        # Chỉ tính .desktop do app/script cũ tạo (gọi claude-profile-launch hoặc có X-Claude-Profile=);
        # file claude-*.desktop/claude-*.png khác (của ứng dụng khác) không phải profile.
        for d in (self.s.app_dir, self.s.desktop_dir):
            if os.path.isdir(d):
                for e in os.listdir(d):
                    if e.startswith("claude-") and e.endswith(".desktop") and _is_profile_desktop(os.path.join(d, e)):
                        found.add(e[len("claude-"): -len(".desktop")])
        for n in self.store.names():
            if os.path.isdir(self.data_dir(n)):
                found.add(n)
        valid = {n.lower() for n in found}
        return sorted(n for n in valid if NAME_RE.match(n) and n not in RESERVED)

    def get(self, name: str) -> Profile:
        route_default = mimeapps.get_default(self.s.mimeapps)
        route_added = mimeapps.get_added(self.s.mimeapps)
        return self._build(name, route_default, route_added)

    def _build(self, name: str, route_default: str, route_added: list[str]) -> Profile:
        base = f"claude-{name}.desktop"
        return Profile(
            name=name,
            data_dir=self.data_dir(name),
            app_desktop=self.app_desktop(name),
            user_desktop=self.user_desktop(name),
            icon_path=self.icon_path(name),
            has_data=os.path.isdir(self.data_dir(name)),
            has_app_desktop=os.path.exists(self.app_desktop(name)),
            has_user_desktop=os.path.exists(self.user_desktop(name)),
            has_icon=os.path.exists(self.icon_path(name)),
            is_route_default=route_default == base,
            in_route_added=base in route_added,
            meta=self.store.get(name),
        )

    def list(self) -> list[Profile]:
        route_default = mimeapps.get_default(self.s.mimeapps)
        route_added = mimeapps.get_added(self.s.mimeapps)
        return [self._build(n, route_default, route_added) for n in self.discover()]

    def exists(self, name: str) -> bool:
        p = self.get(name)
        return p.has_data or p.has_app_desktop or p.has_user_desktop or p.has_icon

    # ---- launcher & desktop entries -----------------------------------
    def launcher_script(self) -> str:
        return (
            "#!/usr/bin/env bash\n"
            f"{LAUNCHER_MARKER}\n"
            "set -euo pipefail\n\n"
            'if [ "$#" -lt 1 ] || [ -z "${1:-}" ]; then\n'
            '    echo "Usage: claude-profile-launch <profile> [args...]" >&2\n'
            "    exit 1\n"
            "fi\n\n"
            'PROFILE="$1"\nshift\n\n'
            f"SO_PATH={shlex.quote(self.s.appid_so)}\n"
            'if [ -r "$SO_PATH" ]; then\n'
            '    export CLAUDE_DESKTOP_NAME="claude-${PROFILE}.desktop"\n'
            '    export LD_PRELOAD="${SO_PATH}${LD_PRELOAD:+:$LD_PRELOAD}"\n'
            "fi\n\n"
            f'exec {shlex.quote(self.s.claude_desktop_bin)} --user-data-dir={shlex.quote(self.s.dummy_root)}/"${{PROFILE}}" "$@"\n'
        )

    def ensure_launcher(self, force: bool = False) -> bool:
        """Install the launcher or refresh an outdated launcher managed by this app."""
        path = Path(self.s.launcher)
        script = self.launcher_script()
        if path.exists() and not force:
            current = path.read_bytes()
            if LAUNCHER_MARKER.encode() not in current.splitlines() or current == script.encode():
                return False
        atomic_write_text(path, script, mode=0o755)
        return True

    def desktop_entry(self, name: str, meta: dict) -> str:
        display = meta.get("display_name") or name
        launcher = desktop_exec_quote(self.s.launcher)
        extra = " ".join(desktop_exec_quote(a) for a in shlex.split(meta.get("extra_args") or ""))
        extra = f" {extra}" if extra else ""
        comment = meta.get("note") or f"Desktop application for Claude.ai ({name})"
        comment = comment.replace("\n", " ")
        new_chat = desktop_exec_quote("claude://claude.ai/new?surface=chat&source=desktop_action")
        new_code = desktop_exec_quote("claude://code/new?source=desktop_action")
        return (
            "[Desktop Entry]\n"
            f"Name=Claude ({display})\n"
            f"Comment={comment}\n"
            "GenericName=AI Assistant\n"
            f"Keywords=AI;Chat;Assistant;Claude;Code;LLM;{name};\n"
            f"Exec={launcher} {name}{extra} %U\n"
            f"Icon={self.icon_path(name)}\n"
            "Type=Application\n"
            "StartupNotify=true\n"
            f"StartupWMClass=claude-{name}\n"
            "SingleMainWindow=true\n"
            "Categories=Utility;Development;\n"
            "MimeType=x-scheme-handler/claude;\n"
            f"TryExec={self.s.claude_desktop_bin}\n"
            "Actions=NewChat;NewCode;\n"
            "X-Claude-Profile-Manager=true\n"
            f"X-Claude-Profile={name}\n\n"
            "[Desktop Action NewChat]\n"
            "Name=New Chat\n"
            f"Exec={launcher} {name}{extra} {new_chat}\n\n"
            "[Desktop Action NewCode]\n"
            "Name=New Claude Code Session\n"
            f"Exec={launcher} {name}{extra} {new_code}\n"
        )

    def _write_desktop(self, dest: str, name: str, meta: dict) -> None:
        atomic_write_text(dest, self.desktop_entry(name, meta), mode=0o755)

    def write_integration(self, name: str, *, desktop_shortcut: bool | None = None,
                          regenerate_icon: bool = True, log: Log = _noop) -> None:
        """Ghi icon + .desktop (menu và tuỳ chọn Desktop) cho profile, rồi làm mới cache."""
        meta = self.store.get(name)
        os.makedirs(self.s.app_dir, exist_ok=True)
        self.ensure_launcher()
        if regenerate_icon or not os.path.exists(self.icon_path(name)):
            color = icons.render_icon(
                name, self.icon_path(name), base_icon=self.s.resolved_base_icon, icon_dir=self.s.icon_dir,
                font_path=self.s.font_path, color=meta.get("color") or "", letter=meta.get("letter") or "",
            )
            if not meta.get("color"):
                self.store.update(name, color=color)
                meta = self.store.get(name)
            log(f"Icon: {self.icon_path(name)}")
        self._write_desktop(self.app_desktop(name), name, meta)
        log(f"App Menu: {self.app_desktop(name)}")
        want_desktop = os.path.exists(self.user_desktop(name)) if desktop_shortcut is None else desktop_shortcut
        if want_desktop:
            os.makedirs(self.s.desktop_dir, exist_ok=True)
            self._write_desktop(self.user_desktop(name), name, meta)
            mark_trusted(self.user_desktop(name))
            log(f"Desktop: {self.user_desktop(name)}")
        elif os.path.exists(self.user_desktop(name)):
            os.remove(self.user_desktop(name))
            log(f"Đã gỡ shortcut Desktop: {self.user_desktop(name)}")
        refresh_desktop_caches(self.s.app_dir, self.s.icon_theme_dir)

    # ---- tạo / clone ---------------------------------------------------
    def source_dir(self, source: str) -> str:
        return self.s.default_data_dir if source == "default" else self.data_dir(source)

    def create(self, name: str, *, display_name: str = "", note: str = "", color: str = "",
               letter: str = "", desktop_shortcut: bool = True, clone_from: str = "",
               clone_mode: str = "empty", extra_args: str = "", log: Log = _noop,
               progress: Callable[[str], None] | None = None) -> Profile:
        name = normalize_name(name)
        err = validate_name(name)
        if err:
            raise ProfileError(err)
        if clone_mode not in CLONE_MODES:
            raise ProfileError(f"Chế độ clone không hợp lệ: {clone_mode}")
        if os.path.isdir(self.data_dir(name)) and clone_mode != "empty":
            raise ProfileError(f"Thư mục dữ liệu {self.data_dir(name)} đã tồn tại, không thể clone đè.")
        if extra_args:
            try:
                shlex.split(extra_args)
            except ValueError as e:
                raise ProfileError(f"Tham số chạy thêm không hợp lệ: {e}") from e

        meta = self.store.get(name)
        meta.update(display_name=display_name, note=note, color=color, letter=letter, extra_args=extra_args)
        if not meta.get("created_at"):
            meta["created_at"] = _dt.datetime.now().isoformat(timespec="seconds")
        self.store.set(name, meta)

        dest = self.data_dir(name)
        if clone_from and clone_mode != "empty":
            src = self.source_dir(clone_from)
            if not os.path.isdir(src):
                raise ProfileError(f"Không tìm thấy dữ liệu nguồn: {src}")
            self.clone_data(src, dest, clone_mode, progress=progress)
            log(f"Đã clone dữ liệu từ '{clone_from}' ({clone_mode}) → {dest}")
        else:
            os.makedirs(dest, exist_ok=True)
            log(f"User data: {dest}")
        self.write_integration(name, desktop_shortcut=desktop_shortcut, log=log)
        return self.get(name)

    @staticmethod
    def clone_data(src: str, dest: str, mode: str, progress: Callable[[str], None] | None = None) -> None:
        if mode == "config":
            os.makedirs(dest, exist_ok=True)
            for item in CONFIG_ONLY_ITEMS:
                s = os.path.join(src, item)
                d = os.path.join(dest, item)
                if os.path.isdir(s):
                    shutil.copytree(s, d, symlinks=True, dirs_exist_ok=True)
                elif os.path.isfile(s):
                    shutil.copy2(s, d)
            return

        def ignore(dirpath: str, names: list[str]) -> set[str]:
            if progress:
                progress(os.path.relpath(dirpath, src))
            at_root = os.path.abspath(dirpath) == os.path.abspath(src)
            return {n for n in names if (at_root and n in CLONE_EXCLUDES) or n.startswith("Singleton")}

        tmp = dest + ".cloning"
        if os.path.exists(tmp):
            shutil.rmtree(tmp)
        try:
            shutil.copytree(src, tmp, symlinks=True, ignore=ignore,
                            ignore_dangling_symlinks=True)
            os.replace(tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def duplicate(self, source: str, new_name: str, *, clone_mode: str = "config",
                  copy_cli: bool = False, log: Log = _noop,
                  progress: Callable[[str], None] | None = None) -> Profile:
        """Nhân bản một profile đã có (metadata + dữ liệu theo clone_mode, tuỳ chọn cả cấu hình CLI)."""
        src_meta = self.store.get(source) if source != "default" else {}
        new_name = normalize_name(new_name)
        p = self.create(
            new_name,
            display_name="",
            note=src_meta.get("note", ""),
            letter="",
            color="",
            desktop_shortcut=os.path.exists(self.user_desktop(source)) if source != "default" else self.s.desktop_shortcut_default,
            clone_from=source,
            clone_mode=clone_mode,
            extra_args=src_meta.get("extra_args", ""),
            log=log,
            progress=progress,
        )
        if src_meta.get("cli"):
            cli = dict(src_meta["cli"])
            cli["custom_dir"] = ""
            if cli.get("mode") == "custom":
                cli["mode"] = "isolated"
            cli["wrapper"] = False
            self.store.update(new_name, cli=cli)
        if copy_cli and source != "default":
            from . import cli_auth
            s_dir = cli_auth.config_dir(self.s, source, self.store.get(source))
            d_dir = cli_auth.config_dir(self.s, new_name, self.store.get(new_name))
            if s_dir and d_dir and os.path.isdir(s_dir) and not os.path.exists(d_dir):
                shutil.copytree(s_dir, d_dir, symlinks=True,
                                ignore=shutil.ignore_patterns("*.lock", "shell-snapshots", "statsig", "todos"))
                log(f"Đã sao chép cấu hình CLI → {d_dir}")
        return p

    # ---- cập nhật ------------------------------------------------------
    def update_meta(self, name: str, *, regenerate: bool = True, desktop_shortcut: bool | None = None,
                    log: Log = _noop, **changes) -> Profile:
        if "extra_args" in changes and changes["extra_args"]:
            try:
                shlex.split(changes["extra_args"])
            except ValueError as e:
                raise ProfileError(f"Tham số chạy thêm không hợp lệ: {e}") from e
        self.store.update(name, **changes)
        if regenerate:
            regen_icon = any(k in changes for k in ("color", "letter")) or not os.path.exists(self.icon_path(name))
            self.write_integration(name, desktop_shortcut=desktop_shortcut, regenerate_icon=regen_icon, log=log)
        return self.get(name)

    def repair(self, name: str, log: Log = _noop) -> Profile:
        """Tạo lại icon + .desktop, giữ nguyên dữ liệu (tương đương chạy lại add-profile)."""
        meta = self.store.get(name)
        if not meta.get("color") and os.path.exists(self.icon_path(name)):
            existing = icons.read_badge_color(self.icon_path(name))
            if existing:
                self.store.update(name, color=existing)
        os.makedirs(self.data_dir(name), exist_ok=True)
        self.write_integration(name, desktop_shortcut=None if os.path.exists(self.user_desktop(name))
                               else self.s.desktop_shortcut_default, log=log)
        return self.get(name)

    def rename(self, old: str, new: str, log: Log = _noop) -> Profile:
        new = normalize_name(new)
        err = validate_name(new)
        if err:
            raise ProfileError(err)
        if old == new:
            return self.get(old)
        if self.exists(new):
            raise ProfileError(f"Profile '{new}' đã tồn tại.")
        if processes.find_pids(self.data_dir(old)):
            raise ProfileError(f"Profile '{old}' đang chạy. Hãy dừng nó trước khi đổi tên.")
        from . import cli_auth
        old_meta = self.store.get(old)
        old_cli_dir = cli_auth.config_dir(self.s, old, old_meta)
        had_shortcut = os.path.exists(self.user_desktop(old))
        old_color = old_meta.get("color") or (icons.read_badge_color(self.icon_path(old)) or "")
        had_wrapper = os.path.exists(cli_auth.wrapper_path(self.s, old))
        # Kiểm tra trước khi đổi bất cứ thứ gì để không bỏ dở giữa chừng.
        moves_cli = old_meta["cli"].get("mode", "isolated") == "isolated" and bool(old_cli_dir) \
            and os.path.isdir(old_cli_dir)
        new_cli_dir = os.path.join(self.s.cli_root, new)
        if moves_cli and os.path.lexists(new_cli_dir):
            raise ProfileError(f"Thư mục CLI {new_cli_dir} đã tồn tại — đổi tên sẽ làm mất đăng nhập CLI. "
                               "Hãy xóa/đổi tên thư mục đó trước.")
        new_wrapper = cli_auth.wrapper_path(self.s, new)
        if had_wrapper and os.path.lexists(new_wrapper) and not cli_auth.is_managed_wrapper(new_wrapper):
            raise ProfileError(f"{new_wrapper} đã tồn tại và không do app quản lý.")

        if os.path.isdir(self.data_dir(old)):
            os.rename(self.data_dir(old), self.data_dir(new))
            log(f"Đã chuyển dữ liệu → {self.data_dir(new)}")
        self.store.rename(old, new)
        self.store.update(new, color=old_color)
        if moves_cli:
            os.makedirs(self.s.cli_root, mode=0o700, exist_ok=True)
            os.rename(old_cli_dir, new_cli_dir)
            log(f"Đã chuyển cấu hình CLI → {new_cli_dir}")
        for path in (self.icon_path(old), self.app_desktop(old), self.user_desktop(old)):
            if os.path.lexists(path):
                os.remove(path)
        if had_wrapper:
            try:
                cli_auth.remove_wrapper(self.s, old)
            except PermissionError as e:  # wrapper cũ không do app tạo → giữ nguyên
                log(str(e))
            cli_auth.write_wrapper(self.s, new, self.store.get(new))
            self.store.update(new, cli={"wrapper": True})
        self.write_integration(new, desktop_shortcut=had_shortcut, log=log)
        mimeapps.replace_desktop(self.s.mimeapps, f"claude-{old}.desktop", f"claude-{new}.desktop")
        refresh_desktop_caches(self.s.app_dir, self.s.icon_theme_dir)
        return self.get(new)

    # ---- xóa -----------------------------------------------------------
    def removal_plan(self, name: str, *, keep_data: bool, remove_cli: bool) -> list[str]:
        from . import cli_auth
        p = self.get(name)
        lines = []
        if p.has_data:
            lines.append((f"Giữ dữ liệu, chuyển vào {self.removed_root()}/: " if keep_data
                          else "Xóa user data: ") + p.data_dir)
        if p.has_icon:
            lines.append(f"Xóa icon: {p.icon_path}")
        if p.has_app_desktop:
            lines.append(f"Xóa mục App Menu: {p.app_desktop}")
        if p.has_user_desktop:
            lines.append(f"Xóa shortcut Desktop: {p.user_desktop}")
        if p.is_route_default:
            lines.append("Đặt lại handler claude:// mặc định (về popup chọn profile)")
        elif p.in_route_added:
            lines.append(f"Gỡ {p.desktop_basename} khỏi mimeapps.list")
        pids = processes.find_pids(p.data_dir)
        if pids:
            lines.append(f"Dừng {len(pids)} tiến trình đang chạy")
        wrapper = cli_auth.wrapper_path(self.s, name)
        if os.path.exists(wrapper) and cli_auth.is_managed_wrapper(wrapper):
            lines.append(f"Xóa lệnh CLI: {wrapper}")
        cli_dir = cli_auth.config_dir(self.s, name, p.meta)
        if remove_cli and p.meta["cli"].get("mode") == "isolated" and cli_dir and os.path.isdir(cli_dir):
            lines.append(f"Xóa cấu hình + đăng nhập CLI: {cli_dir}")
        return lines

    def remove(self, name: str, *, keep_data: bool = False, remove_cli: bool = False,
               log: Log = _noop) -> list[str]:
        from . import cli_auth
        name = normalize_name(name)
        if validate_name(name):
            raise ProfileError(validate_name(name) or "")
        p = self.get(name)
        meta = p.meta
        done: list[str] = []
        # Luôn dừng tiến trình trước: Electron đang chạy sẽ ghi tiếp vào thư mục bị xóa/chuyển.
        n = processes.stop(p.data_dir)
        if n:
            done.append(f"Đã dừng {n} tiến trình")
        root = os.path.realpath(self.s.dummy_root)
        target = os.path.realpath(p.data_dir)
        if os.path.isdir(p.data_dir):
            if os.path.islink(p.data_dir) or os.path.dirname(target) != root or target == root:
                raise ProfileError(f"Từ chối xóa/chuyển đường dẫn ngoài {root}: {target}")
            if keep_data:
                dest = self._archive_dest(name)
                os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
                os.rename(p.data_dir, dest)
                done.append(f"Đã chuyển user data → {dest}")
            else:
                shutil.rmtree(p.data_dir)
                done.append(f"Đã xóa user data: {p.data_dir}")
        for label, path in (("icon", p.icon_path), ("App Menu", p.app_desktop), ("Desktop", p.user_desktop)):
            if os.path.lexists(path):
                os.remove(path)
                done.append(f"Đã xóa {label}: {path}")
        fallback = self.s.dispatcher_desktop if os.path.exists(
            os.path.join(self.s.app_dir, self.s.dispatcher_desktop)) else self.s.default_desktop_file
        reset = mimeapps.remove_desktop(self.s.mimeapps, p.desktop_basename, fallback)
        if reset:
            done.append(f"Đã đặt lại claude:// mặc định: {reset}")
        wrapper = cli_auth.wrapper_path(self.s, name)
        try:
            if cli_auth.remove_wrapper(self.s, name):
                done.append(f"Đã xóa lệnh CLI: {wrapper}")
        except PermissionError as e:
            done.append(f"Giữ nguyên {wrapper}: {e}")
        cli_dir = cli_auth.config_dir(self.s, name, meta)
        if remove_cli and meta["cli"].get("mode") == "isolated" and cli_dir and os.path.isdir(cli_dir):
            cli_root = os.path.realpath(self.s.cli_root)
            if os.path.dirname(os.path.realpath(cli_dir)) == cli_root:
                shutil.rmtree(cli_dir)
                done.append(f"Đã xóa cấu hình CLI: {cli_dir}")
        self.store.delete(name)
        refresh_desktop_caches(self.s.app_dir, self.s.icon_theme_dir)
        for line in done:
            log(line)
        return done

    def removed_root(self) -> str:
        return os.path.join(self.s.dummy_root, REMOVED_DIR)

    def _archive_dest(self, name: str) -> str:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = os.path.join(self.removed_root(), f"{name}-{stamp}")
        i = 1
        while os.path.lexists(dest):
            dest = os.path.join(self.removed_root(), f"{name}-{stamp}-{i}")
            i += 1
        return dest

    # ---- chạy / dừng ---------------------------------------------------
    def launch_argv(self, name: str, url: str = "") -> tuple[list[str], dict[str, str]]:
        env = clean_env()
        if name == "default":
            argv = [self.s.claude_desktop_bin]
        else:
            meta = self.store.get(name)
            if os.path.isfile(self.s.appid_so) and os.access(self.s.appid_so, os.R_OK):
                env["CLAUDE_DESKTOP_NAME"] = f"claude-{name}.desktop"
                env["LD_PRELOAD"] = self.s.appid_so + (":" + env["LD_PRELOAD"] if env.get("LD_PRELOAD") else "")
            argv = [self.s.claude_desktop_bin, f"--user-data-dir={self.data_dir(name)}"]
            argv += shlex.split(meta.get("extra_args") or "")
        if url:
            argv.append(url)
        return argv, env

    def launch(self, name: str, url: str = "", guard_route: bool = True) -> None:
        """Mở Claude Desktop. guard_route: giữ route claude:// hiện tại (Claude Desktop tự đăng ký làm handler
        khi khởi động — xem route_guard)."""
        if name != "default":
            os.makedirs(self.data_dir(name), exist_ok=True)
        argv, env = self.launch_argv(name, url)
        if not os.path.exists(argv[0]):
            raise ProfileError(f"Không tìm thấy Claude Desktop: {argv[0]}")
        before = mimeapps.get_default(self.s.mimeapps) if guard_route else ""
        subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, cwd=os.path.expanduser("~"))
        if guard_route:
            launched = self.s.default_desktop_file if name == "default" else f"claude-{name}.desktop"
            g = route_guard.spawn(self.s, before, launched, self.known_desktops())
            if g:
                self._guards = [x for x in self._guards if x.poll() is None] + [g]

    def _stop_guards(self) -> None:
        for g in self._guards:
            if g.poll() is None:
                g.terminate()
        self._guards = []

    def stop(self, name: str) -> int:
        return processes.stop(self.data_dir(name))

    def running(self) -> dict[str, list[int]]:
        dirs = {n: self.data_dir(n) for n in self.discover()}
        return processes.scan_running(dirs)

    # ---- định tuyến đăng nhập claude:// --------------------------------
    def known_desktops(self) -> list[str]:
        return [self.s.dispatcher_desktop] + [f"claude-{n}.desktop" for n in self.discover()] + [self.s.default_desktop_file]

    def route_target(self) -> str:
        """'popup' | 'default' | <tên profile> | '' (chưa đặt) | 'other:<desktop>'."""
        cur = mimeapps.get_default(self.s.mimeapps)
        if not cur:
            return ""
        if cur == self.s.dispatcher_desktop:
            return "popup"
        if cur == self.s.default_desktop_file:
            return "default"
        if cur.startswith("claude-") and cur.endswith(".desktop"):
            n = cur[len("claude-"):-len(".desktop")]
            if n in self.discover():
                return n
        return f"other:{cur}"

    def set_route(self, target: str) -> str:
        self._stop_guards()  # người dùng chủ động chọn route → không khôi phục route cũ nữa
        if target in ("popup", "", "chooser", "prompt"):
            desktop = self.s.dispatcher_desktop
        elif target in ("default", "claude"):
            desktop = self.s.default_desktop_file
        else:
            if target not in self.discover():
                raise ProfileError(f"Profile không hợp lệ: '{target}'")
            desktop = f"claude-{target}.desktop"
        mimeapps.set_default(self.s.mimeapps, desktop, self.known_desktops())
        refresh_desktop_caches(self.s.app_dir, self.s.icon_theme_dir)
        return desktop


def default_profile_info(settings: Settings) -> dict:
    return {"data_dir": settings.default_data_dir, "exists": os.path.isdir(settings.default_data_dir)}
