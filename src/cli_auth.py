"""Tích hợp Claude Code CLI theo từng profile.

Mỗi profile có một CLAUDE_CONFIG_DIR riêng (mặc định ~/.claude-cli/<profile>), nhờ đó
đăng nhập (`claude auth login`), settings, MCP và lịch sử của CLI tách biệt giữa các profile.
"""
from __future__ import annotations

import glob
import json
import os
import shlex
import shutil
import subprocess
from typing import Any

from .config import Settings, atomic_write_text
from .util import clean_env, stripped_env_names

WRAPPER_MARKER = "# Managed by Claude Profile Manager (CLI wrapper)"
# Đánh dấu tiến trình CLI do app/wrapper mở, để processes không nhầm là tiến trình Claude Desktop
# (binary CLI có thể nằm trong data dir của một profile).
PROFILE_ENV = "CLAUDE_PROFILE_MANAGER_PROFILE"
SECRET_ENV_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
SEEDABLE = {
    "settings.json": "settings.json (quyền, hooks, model...)",
    "CLAUDE.md": "CLAUDE.md (chỉ dẫn toàn cục)",
    "agents": "agents/ (subagent)",
    "commands": "commands/ (slash command)",
    "skills": "skills/",
    "output-styles": "output-styles/",
    "mcp": "MCP server cấp user (từ ~/.claude.json)",
}
LOGIN_METHODS = {"claudeai": "Gói Claude (Pro/Max/Team)", "console": "Anthropic Console (API)", "sso": "SSO doanh nghiệp"}


def config_dir(settings: Settings, name: str, meta: dict) -> str | None:
    """Đường dẫn CLAUDE_CONFIG_DIR; None = dùng chung ~/.claude (không đặt biến)."""
    cli = meta.get("cli") or {}
    mode = cli.get("mode", "isolated")
    if mode == "shared":
        return None
    if mode == "custom" and cli.get("custom_dir"):
        return os.path.expanduser(cli["custom_dir"])
    return os.path.join(settings.cli_root, name)


def effective_config_dir(settings: Settings, name: str, meta: dict) -> str:
    return config_dir(settings, name, meta) or os.path.expanduser("~/.claude")


def wrapper_path(settings: Settings, name: str) -> str:
    return os.path.join(settings.wrapper_dir, f"claude-{name}")


def _version_key(path: str) -> tuple:
    parts = path.split(os.sep)
    ver = parts[-3] if len(parts) >= 3 else "0"
    out = []
    for x in ver.split("."):
        out.append(int(x) if x.isdigit() else 0)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0
    return tuple(out) + (mtime,)


def bundled_binaries(settings: Settings) -> list[str]:
    """Binary Claude Code mà Claude Desktop tải về. Ưu tiên bản mới nhất; cùng phiên bản thì ưu tiên
    bản của Claude gốc (dùng binary nằm trong data dir của một profile khiến profile đó trông như
    "đang chạy" và có thể bị xóa khi xóa profile)."""
    default_root = os.path.join(settings.default_data_dir, "claude-code") + os.sep
    pats = [os.path.join(settings.default_data_dir, "claude-code", "*", "*", "claude"),
            os.path.join(settings.dummy_root, "*", "claude-code", "*", "*", "claude")]
    found = []
    for pat in pats:
        found += [p for p in glob.glob(pat) if os.access(p, os.X_OK) and p not in found]

    def key(p: str) -> tuple:
        k = _version_key(p)
        return k[:-1] + (1 if p.startswith(default_root) else 0, k[-1])

    return sorted(found, key=key, reverse=True)


def candidate_binaries(settings: Settings) -> list[str]:
    out: list[str] = []
    if settings.cli_binary:
        out.append(os.path.expanduser(settings.cli_binary))
    w = shutil.which("claude")
    if w:
        out.append(w)
    for p in ("~/.local/bin/claude", "~/.claude/local/claude", "~/.npm-global/bin/claude"):
        p = os.path.expanduser(p)
        if os.access(p, os.X_OK):
            out.append(p)
    out += bundled_binaries(settings)
    dedup: list[str] = []
    for p in out:
        if p not in dedup and os.path.isfile(p) and os.access(p, os.X_OK):
            dedup.append(p)
    return dedup


def find_binary(settings: Settings) -> str | None:
    c = candidate_binaries(settings)
    return c[0] if c else None


def binary_version(binary: str) -> str:
    try:
        r = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15,
                           env=clean_env(), cwd=os.path.expanduser("~"))
        return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def build_env(settings: Settings, name: str, meta: dict, base: dict[str, str] | None = None,
              extra: dict[str, str] | None = None) -> dict[str, str]:
    env = clean_env(base)
    cli = meta.get("cli") or {}
    custom_env: dict[str, str] = {k: str(v) for k, v in (cli.get("env") or {}).items() if k}
    cdir = config_dir(settings, name, meta)
    if cdir:
        # profile cô lập: không để khoá API của shell lấn át đăng nhập của profile
        for k in SECRET_ENV_NAMES:
            if k not in custom_env:
                env.pop(k, None)
        env["CLAUDE_CONFIG_DIR"] = cdir
    env[PROFILE_ENV] = name
    env.update(custom_env)
    env.update(extra or {})
    return env


def env_unset_names(settings: Settings, name: str, meta: dict) -> list[str]:
    names = set(stripped_env_names())
    custom_env = (meta.get("cli") or {}).get("env") or {}
    if config_dir(settings, name, meta):
        names.update(k for k in SECRET_ENV_NAMES if k not in custom_env)
    names.discard("CLAUDE_CONFIG_DIR")
    return sorted(names)


def env_assignments(settings: Settings, name: str, meta: dict) -> dict[str, str]:
    out: dict[str, str] = {PROFILE_ENV: name}
    cdir = config_dir(settings, name, meta)
    if cdir:
        out["CLAUDE_CONFIG_DIR"] = cdir
    for k, v in ((meta.get("cli") or {}).get("env") or {}).items():
        if k:
            out[k] = str(v)
    return out


def command_with_env(settings: Settings, name: str, meta: dict, argv: list[str],
                     extra: dict[str, str] | None = None) -> list[str]:
    """argv bọc bằng `env -u ... K=V ...` để dùng trong terminal ngoài (không kế thừa env của app)."""
    cmd = ["env"]
    for n in env_unset_names(settings, name, meta):
        cmd += ["-u", n]
    if not config_dir(settings, name, meta):
        cmd += ["-u", "CLAUDE_CONFIG_DIR"]
    for k, v in {**env_assignments(settings, name, meta), **(extra or {})}.items():
        cmd.append(f"{k}={v}")
    return cmd + argv


def account_label(st: dict[str, Any]) -> str:
    """Email/tài khoản trong kết quả `claude auth status --json` (rỗng nếu không có)."""
    for key in ("email", "emailAddress", "account", "userEmail"):
        v = st.get(key)
        if isinstance(v, str) and v:
            return v
        if isinstance(v, dict):
            who = v.get("email") or v.get("emailAddress") or ""
            if who:
                return who
    return ""


def login_argv(binary: str, meta: dict) -> list[str]:
    cli = meta.get("cli") or {}
    argv = [binary, "auth", "login"]
    method = cli.get("login_method", "claudeai")
    if method == "console":
        argv.append("--console")
    elif method == "sso":
        argv.append("--sso")
    else:
        argv.append("--claudeai")
    if cli.get("email"):
        argv += ["--email", cli["email"]]
    return argv


def logout_argv(binary: str) -> list[str]:
    return [binary, "auth", "logout"]


def status(settings: Settings, name: str, meta: dict, binary: str | None = None, timeout: int = 30) -> dict[str, Any]:
    binary = binary or find_binary(settings)
    if not binary:
        return {"error": "Không tìm thấy Claude Code CLI. Cài 'claude' hoặc chỉ đường dẫn trong Cài đặt."}
    cdir = config_dir(settings, name, meta)
    if cdir:
        os.makedirs(cdir, mode=0o700, exist_ok=True)
    try:
        r = subprocess.run([binary, "auth", "status", "--json"], capture_output=True, text=True,
                           timeout=timeout, env=build_env(settings, name, meta), cwd=os.path.expanduser("~"),
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"error": "Hết thời gian chờ 'claude auth status'."}
    except OSError as e:
        return {"error": f"Không chạy được CLI: {e}"}
    text = r.stdout.strip()
    start = text.find("{")
    if start >= 0:
        try:
            data = json.loads(text[start:])
            if isinstance(data, dict):
                data.setdefault("configDirectory", effective_config_dir(settings, name, meta))
                return data
        except ValueError:
            pass
    return {"error": (r.stderr or r.stdout or f"exit {r.returncode}").strip()[:500]}


def summarize_status(st: dict[str, Any]) -> tuple[bool, str]:
    """(đã đăng nhập?, mô tả ngắn)."""
    if st.get("error"):
        return False, st["error"]
    if not st.get("loggedIn"):
        return False, "Chưa đăng nhập"
    who = account_label(st)
    method = st.get("authMethod") or ""
    org = st.get("organizationName") or st.get("orgName") or ""
    bits = [b for b in (who, method, org) if b]
    return True, "Đã đăng nhập" + (f" — {' · '.join(bits)}" if bits else "")


def wrapper_script(settings: Settings, name: str, meta: dict) -> str:
    lines = [
        "#!/usr/bin/env bash",
        WRAPPER_MARKER,
        f"# Profile: {name} — chạy Claude Code CLI với cấu hình/đăng nhập riêng của profile.",
        "set -euo pipefail",
        "",
    ]
    for n in env_unset_names(settings, name, meta):
        lines.append(f"unset {n}")
    if not config_dir(settings, name, meta):
        lines.append("unset CLAUDE_CONFIG_DIR")
    for k, v in env_assignments(settings, name, meta).items():
        lines.append(f"export {k}={shlex.quote(v)}")
    pinned = os.path.expanduser(settings.cli_binary) if settings.cli_binary else ""
    lines += [
        "",
        "find_claude() {",
        '    if [ -n "${CLAUDE_BIN:-}" ]; then printf "%s\\n" "$CLAUDE_BIN"; return; fi',
    ]
    if pinned:
        lines.append(f"    if [ -x {shlex.quote(pinned)} ]; then printf '%s\\n' {shlex.quote(pinned)}; return; fi")
    lines += [
        "    if command -v claude >/dev/null 2>&1; then command -v claude; return; fi",
        '    for p in "$HOME/.local/bin/claude" "$HOME/.claude/local/claude"; do',
        '        if [ -x "$p" ]; then printf "%s\\n" "$p"; return; fi',
        "    done",
        "    local best",
        f"    best=$(ls -1 {shlex.quote(settings.default_data_dir)}/claude-code/*/*/claude "
        f"{shlex.quote(settings.dummy_root)}/*/claude-code/*/*/claude 2>/dev/null \\",
        "        | awk -F/ '{print $(NF-2) \"\\t\" $0}' | sort -V | tail -n1 | cut -f2-)",
        '    [ -n "$best" ] && printf "%s\\n" "$best"',
        "}",
        "",
        'BIN="$(find_claude || true)"',
        'if [ -z "$BIN" ]; then',
        '    echo "claude-' + name + ': không tìm thấy Claude Code CLI (đặt CLAUDE_BIN=...)" >&2',
        "    exit 127",
        "fi",
        f"mkdir -p -m 700 {shlex.quote(config_dir(settings, name, meta))}" if config_dir(settings, name, meta) else ":",
        'exec "$BIN" "$@"',
        "",
    ]
    return "\n".join(lines)


def write_wrapper(settings: Settings, name: str, meta: dict) -> str:
    path = wrapper_path(settings, name)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                head = fh.read(400)
        except OSError:
            head = ""
        if WRAPPER_MARKER not in head:
            raise FileExistsError(f"{path} đã tồn tại và không do app quản lý — không ghi đè.")
    atomic_write_text(path, wrapper_script(settings, name, meta), mode=0o755)
    return path


def is_managed_wrapper(path: str) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return WRAPPER_MARKER in fh.read(400)
    except OSError:
        return False


def remove_wrapper(settings: Settings, name: str) -> bool:
    path = wrapper_path(settings, name)
    if not os.path.lexists(path):
        return False
    if os.path.islink(path) or not is_managed_wrapper(path):
        raise PermissionError(f"{path} không do app quản lý — không xóa.")
    os.remove(path)
    return True


def credentials_present(settings: Settings, name: str, meta: dict) -> bool:
    return os.path.isfile(os.path.join(effective_config_dir(settings, name, meta), ".credentials.json"))


def seed_config(settings: Settings, name: str, meta: dict, items: list[str], *,
                source_dir: str | None = None, overwrite: bool = False) -> list[str]:
    """Sao chép cấu hình từ ~/.claude (hoặc source_dir) sang CLAUDE_CONFIG_DIR của profile.

    Không bao giờ sao chép thông tin đăng nhập (.credentials.json).
    """
    dest = config_dir(settings, name, meta)
    if not dest:
        raise ValueError("Profile đang dùng chung ~/.claude, không cần sao chép.")
    src = source_dir or os.path.expanduser("~/.claude")
    if os.path.realpath(src) == os.path.realpath(dest):
        raise ValueError("Nguồn và đích trùng nhau.")
    os.makedirs(dest, mode=0o700, exist_ok=True)
    done: list[str] = []
    for item in items:
        if item == "mcp":
            done += _seed_mcp(src, dest, overwrite)
            continue
        if item not in SEEDABLE:
            continue
        s = os.path.join(src, item)
        d = os.path.join(dest, item)
        if not os.path.exists(s):
            continue
        if os.path.exists(d) and not overwrite:
            done.append(f"Bỏ qua (đã có): {item}")
            continue
        if os.path.isdir(s):
            shutil.copytree(s, d, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(s, d)
        done.append(f"Đã sao chép: {item}")
    return done


def _seed_mcp(src_dir: str, dest_dir: str, overwrite: bool) -> list[str]:
    # ~/.claude.json nằm ở HOME khi dùng mặc định; ở trong config dir khi có CLAUDE_CONFIG_DIR
    candidates = [os.path.join(src_dir, ".claude.json")]
    if os.path.realpath(src_dir) == os.path.realpath(os.path.expanduser("~/.claude")):
        candidates.insert(0, os.path.expanduser("~/.claude.json"))
    src_file = next((c for c in candidates if os.path.isfile(c)), None)
    if not src_file:
        return ["Không tìm thấy file .claude.json nguồn cho MCP"]
    try:
        with open(src_file, encoding="utf-8") as fh:
            servers = (json.load(fh) or {}).get("mcpServers") or {}
    except (OSError, ValueError) as e:
        return [f"Không đọc được {src_file}: {e}"]
    if not servers:
        return ["Nguồn không có MCP server cấp user"]
    dest_file = os.path.join(dest_dir, ".claude.json")
    data: dict[str, Any] = {}
    if os.path.isfile(dest_file):
        try:
            with open(dest_file, encoding="utf-8") as fh:
                data = json.load(fh) or {}
        except (OSError, ValueError):
            return [f"{dest_file} hỏng JSON — bỏ qua MCP"]
    cur = data.get("mcpServers") or {}
    added = 0
    for k, v in servers.items():
        if k not in cur or overwrite:
            cur[k] = v
            added += 1
    data["mcpServers"] = cur
    atomic_write_text(dest_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=0o600)
    return [f"Đã thêm {added} MCP server vào {dest_file}"]


def shell_snippet(settings: Settings, name: str, meta: dict) -> str:
    """Đoạn lệnh export để dán vào shell."""
    out = []
    for k, v in env_assignments(settings, name, meta).items():
        out.append(f"export {k}={shlex.quote(v)}")
    return "\n".join(out) if out else "# Profile dùng chung ~/.claude — không cần biến môi trường"
