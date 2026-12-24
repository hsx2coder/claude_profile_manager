"""Cấu hình ứng dụng và kho metadata của profile.

Giá trị mặc định khớp với các script cũ (claude-add-profile.sh, claude-remove-profile.sh,
claude-rearm-auth.sh) để app đọc được profile đã tạo trước đó.
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any


SYSTEM_CLAUDE_DESKTOP_BIN = "/usr/bin/claude-desktop"


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _xdg_desktop_dir() -> str:
    try:
        out = subprocess.run(
            ["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=3
        ).stdout.strip()
        if out and out != str(_home()):
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return str(_home() / "Desktop")


def config_home() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(_home() / ".config")
    return Path(base) / "claude-profile-manager"


def atomic_write_text(path: str | os.PathLike, text: str, mode: int | None = None) -> None:
    """Ghi file nguyên tử: ghi file tạm cùng thư mục rồi os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        elif path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclasses.dataclass
class Settings:
    dummy_root: str = ""
    app_dir: str = ""
    desktop_dir: str = ""
    icon_dir: str = ""
    mimeapps: str = ""
    claude_desktop_bin: str = SYSTEM_CLAUDE_DESKTOP_BIN
    default_desktop_file: str = "com.anthropic.Claude.desktop"
    default_data_dir: str = ""
    launcher: str = ""
    appid_so: str = ""
    base_icon: str = ""
    font_path: str = "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"
    dispatcher_desktop: str = "claude-auth-dispatcher.desktop"
    cli_root: str = ""
    cli_binary: str = ""  # rỗng = tự dò
    wrapper_dir: str = ""
    terminal: str = ""  # rỗng = tự dò
    desktop_shortcut_default: bool = True
    notifications: bool = True
    auto_refresh_seconds: int = 3
    desktop_claude_dir: str = ""  # nơi Claude Desktop lưu transcript tab Code (mặc định ~/.claude)
    route_guard_seconds: int = 30  # giữ route claude:// sau khi mở profile; 0 = tắt

    def __post_init__(self) -> None:
        h = _home()
        if not self.claude_desktop_bin or (
            self.claude_desktop_bin == SYSTEM_CLAUDE_DESKTOP_BIN
            and not shutil.which(SYSTEM_CLAUDE_DESKTOP_BIN)
        ):
            self.claude_desktop_bin = (
                shutil.which(str(h / ".local/bin/claude-desktop"))
                or shutil.which("claude-desktop")
                or SYSTEM_CLAUDE_DESKTOP_BIN
            )
        defaults = {
            "dummy_root": str(h / ".claude-dummy"),
            "app_dir": str(h / ".local/share/applications"),
            "desktop_dir": _xdg_desktop_dir(),
            "icon_dir": str(h / ".local/share/icons/hicolor/256x256/apps"),
            "mimeapps": str(h / ".config/mimeapps.list"),
            "default_data_dir": str(h / ".config/Claude"),
            "launcher": str(h / ".local/bin/claude-profile-launch"),
            "appid_so": str(h / ".local/lib/libclaude-appid.so"),
            "cli_root": str(h / ".claude-cli"),
            "wrapper_dir": str(h / ".local/bin"),
            "desktop_claude_dir": str(h / ".claude"),
        }
        for key, value in defaults.items():
            if not getattr(self, key):
                setattr(self, key, value)
    @property
    def resolved_base_icon(self) -> str:
        if self.base_icon:
            return os.path.expanduser(self.base_icon)

        binary = Path(self.claude_desktop_bin).expanduser().resolve()
        user_data = Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local/share")
        data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(os.pathsep)
        themed_icon = Path("icons/hicolor/256x256/apps/claude-desktop.png")
        candidates = (
            user_data / themed_icon,
            *(Path(directory) / themed_icon for directory in data_dirs if directory),
            binary.parent / "resources/icon.png",
            Path("/usr/lib/claude-desktop/resources/icon.png"),
        )
        return next((str(path) for path in candidates if path.is_file()), "")

    @property
    def icon_theme_dir(self) -> str:
        p = self.icon_dir
        suffix = "/256x256/apps"
        return p[: -len(suffix)] if p.endswith(suffix) else str(Path(p).parent.parent)

    # ---- persist -------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or (config_home() / "settings.json")
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        fields = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in fields})

    def save(self, path: Path | None = None) -> None:
        path = path or (config_home() / "settings.json")
        atomic_write_text(path, json.dumps(dataclasses.asdict(self), indent=2, ensure_ascii=False) + "\n")


DEFAULT_META: dict[str, Any] = {
    "display_name": "",
    "note": "",
    "color": "",  # "#rrggbb" hoặc rỗng = tự chọn
    "letter": "",
    "extra_args": "",
    "created_at": "",
    "cli": {
        "mode": "isolated",  # isolated | shared | custom
        "custom_dir": "",
        "env": {},
        "wrapper": False,
        "login_method": "claudeai",  # claudeai | console | sso
        "email": "",
        "workdir": "",
        "login_browser": "private",  # private | default | manual (xem browsers.LOGIN_BROWSER_MODES)
        "browser": "",  # id trình duyệt; rỗng = trình duyệt mặc định
    },
}


def _merge_defaults(meta: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(DEFAULT_META))
    for k, v in (meta or {}).items():
        if k == "cli" and isinstance(v, dict):
            out["cli"].update(v)
        else:
            out[k] = v
    if not isinstance(out["cli"].get("env"), dict):
        out["cli"]["env"] = {}
    return out


class MetaStore:
    """Lưu metadata profile (tên hiển thị, ghi chú, cấu hình CLI...) ở profiles.json (0600)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (config_home() / "profiles.json")
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        with self._lock:
            if self.path.is_file():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    self._data = raw.get("profiles", {}) if isinstance(raw, dict) else {}
                except (OSError, ValueError):
                    self._data = {}
            else:
                self._data = {}

    def _save(self) -> None:
        atomic_write_text(
            self.path,
            json.dumps({"version": 1, "profiles": self._data}, indent=2, ensure_ascii=False) + "\n",
            mode=0o600,
        )

    def get(self, name: str) -> dict[str, Any]:
        with self._lock:
            return _merge_defaults(self._data.get(name, {}))

    def set(self, name: str, meta: dict[str, Any]) -> None:
        with self._lock:
            self._data[name] = _merge_defaults(meta)
            self._save()

    def update(self, name: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            meta = self.get(name)
            for k, v in changes.items():
                if k == "cli" and isinstance(v, dict):
                    meta["cli"].update(v)
                else:
                    meta[k] = v
            self._data[name] = meta
            self._save()
            return meta

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            if old in self._data:
                self._data[new] = self._data.pop(old)
                self._save()

    def delete(self, name: str) -> None:
        with self._lock:
            if self._data.pop(name, None) is not None:
                self._save()

    def names(self) -> list[str]:
        with self._lock:
            return list(self._data.keys())
