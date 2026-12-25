"""Chép / đồng bộ session Claude Code giữa các profile (không phụ thuộc GTK).

Hai loại session:
  * DESKTOP — tab Code của Claude Desktop: metadata ở
    <data_dir>/claude-code-sessions/<account>/<org>/local_<uuid>.json, transcript dùng chung ở
    <desktop_claude_dir>/projects/<slug>/<cliSessionId>.jsonl (+ thư mục <cliSessionId>/ kèm theo).
  * CLI — Claude Code CLI của profile: <config_dir>/projects/<slug>/<uuid>.jsonl.

Sao chép = fork: transcript được nhân bản sang id mới (nguồn giữ nguyên), hai bên chat tiếp độc lập.
Sổ ghi (session-sync.json) nối nguồn ↔ bản sao thành "họ" để "Đồng bộ tất cả" không chép trùng, không chép
ngược, và không hồi sinh bản sao người dùng đã xóa.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Callable, Iterable

from . import cli_auth, processes
from .config import atomic_write_text, config_home
from .util import human_size

DESKTOP = "desktop"
CLI = "cli"
KINDS = (DESKTOP, CLI)
DEFAULT = "default"
KIND_LABELS = {DESKTOP: "Code (Desktop)", CLI: "CLI"}

_HEAD = 64 * 1024
_TAIL = 256 * 1024
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# Trường gắn với tài khoản / phiên chạy của profile nguồn: đặt lại khi chép (Desktop tự sinh lại — spike 6.1).
RESET_FIELDS = {"remoteMcpServersConfig": [], "startedFromEnvironmentId": None, "remoteControlAutoEligible": False,
                "steeredByRemoteClient": False, "interruptedAwaitingPerson": None}
DROP_FIELDS = ("promptAppendSnapshot", "toolSurfaceSnapshot")

# Thinking chỉ dùng được trong tổ chức đã tạo ra nó → bỏ khi chép sang tổ chức khác.
THINKING_TYPES = ("thinking", "redacted_thinking")
_STRIP_MARKERS = (b'"thinking"', b'"redacted_thinking"', b'"api-request')
# Giá trị của các khoá tham chiếu (parentUuid, leafUuid, sourceToolAssistantUUID…).
_UUID_REF = re.compile(rb'[Uu](?:uid|UID)":\s*"([0-9a-f-]{36})"')


class SessionError(Exception):
    pass


class TargetRunning(SessionError):
    def __init__(self, profile: str) -> None:
        super().__init__(f"Claude Desktop của '{profile}' đang mở — session mới chỉ hiện sau khi mở lại.")
        self.profile = profile


@dataclasses.dataclass
class Session:
    kind: str
    profile: str
    id: str  # desktop: local_<uuid>; cli: uuid
    cli_id: str
    title: str
    cwd: str
    created: float  # epoch giây
    updated: float
    archived: bool
    size: int  # byte: transcript + thư mục kèm
    transcript: str  # "" nếu không tìm thấy
    meta_path: str = ""

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.profile, self.id)

    @property
    def key_str(self) -> str:
        return "\t".join(self.key)

    @property
    def can_copy(self) -> bool:
        return bool(self.transcript) and os.path.isfile(self.transcript)

    def to_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d["created"] = _iso(self.created)
        d["updated"] = _iso(self.updated)
        return d


def _iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else ""


# ---- profile & thư mục ---------------------------------------------------------
def claude_dir(pm) -> str:
    return pm.s.desktop_claude_dir or os.path.expanduser("~/.claude")


def desktop_profiles(pm) -> list[str]:
    return [DEFAULT, *pm.discover()]


def desktop_data_dir(pm, profile: str) -> str:
    return pm.s.default_data_dir if profile == DEFAULT else pm.data_dir(profile)


def cli_locations(pm) -> dict[str, str]:
    """profile → realpath thư mục cấu hình CLI. Hai profile cùng thư mục chỉ tính một lần (chủ = 'default'
    nếu trùng ~/.claude, ngược lại tên đứng trước). Profile dùng chung ~/.claude không có mục riêng; profile chưa
    từng dùng CLI (thư mục chưa tồn tại) không được tính để không tạo thư mục cấu hình rỗng."""
    locs = {DEFAULT: os.path.realpath(claude_dir(pm))}
    seen = set(locs.values())
    for name in sorted(pm.discover()):
        d = cli_auth.config_dir(pm.s, name, pm.store.get(name))
        if not d or not os.path.isdir(d):
            continue
        rp = os.path.realpath(d)
        if rp not in seen:
            seen.add(rp)
            locs[name] = rp
    return locs


def cli_owner(pm, profile: str) -> str:
    """Profile 'chủ' của thư mục CLI mà profile này dùng."""
    locs = cli_locations(pm)
    if profile in locs:
        return profile
    d = cli_auth.effective_config_dir(pm.s, profile, pm.store.get(profile))
    rp = os.path.realpath(d)
    return next((p for p, loc in locs.items() if loc == rp), profile)


def is_running(pm, profile: str) -> bool:
    if profile == DEFAULT:
        return bool(processes.find_default_pids(pm.s.claude_desktop_bin))
    return bool(processes.find_pids(pm.data_dir(profile)))


def stop_profile(pm, profile: str) -> int:
    if profile == DEFAULT:
        return processes.stop_default(pm.s.claude_desktop_bin)
    return pm.stop(profile)


def _desktop_target_dir(pm, profile: str) -> str | None:
    """Thư mục <account>/<org> nhận metadata: nơi có local_*.json sửa gần nhất (account đang dùng);
    không có session nào thì lấy thư mục org sửa gần nhất; chưa từng mở tab Code → None."""
    base = os.path.join(desktop_data_dir(pm, profile), "claude-code-sessions")
    best_file: tuple[float, str] | None = None
    best_dir: tuple[float, str] | None = None
    for acct in _listdir(base):
        ad = os.path.join(base, acct)
        for org in _listdir(ad):
            od = os.path.join(ad, org)
            if not os.path.isdir(od):
                continue
            try:
                m = os.path.getmtime(od)
            except OSError:
                continue
            if best_dir is None or m > best_dir[0]:
                best_dir = (m, od)
            for f in _listdir(od):
                if f.startswith("local_") and f.endswith(".json"):
                    try:
                        fm = os.path.getmtime(os.path.join(od, f))
                    except OSError:
                        continue
                    if best_file is None or fm > best_file[0]:
                        best_file = (fm, od)
    if best_file:
        return best_file[1]
    return best_dir[1] if best_dir else None


def _listdir(path: str) -> list[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def _tree_size(path: str) -> int:
    total = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        total += _tree_size(e.path)
                    else:
                        total += e.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _transcript_size(path: str) -> int:
    if not path:
        return 0
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    return size + _tree_size(path[: -len(".jsonl")])


# ---- quét session --------------------------------------------------------------
def _transcript_index(root: str) -> dict[str, str]:
    """stem (uuid) → đường dẫn jsonl trong <root>/projects/*/."""
    out: dict[str, str] = {}
    proj = os.path.join(root, "projects")
    for d in _listdir(proj):
        pd = os.path.join(proj, d)
        for f in _listdir(pd):
            if f.endswith(".jsonl"):
                out.setdefault(f[: -len(".jsonl")], os.path.join(pd, f))
    return out


def _list_desktop(pm, profile: str, index: dict[str, str]) -> list[Session]:
    out: list[Session] = []
    base = os.path.join(desktop_data_dir(pm, profile), "claude-code-sessions")
    for acct in _listdir(base):
        for org in _listdir(os.path.join(base, acct)):
            od = os.path.join(base, acct, org)
            for f in _listdir(od):
                if not (f.startswith("local_") and f.endswith(".json")):
                    continue
                path = os.path.join(od, f)
                try:
                    with open(path, encoding="utf-8") as fh:
                        meta = json.load(fh)
                except (OSError, ValueError):
                    continue  # metadata hỏng: bỏ qua file này, không làm hỏng cả danh sách
                if not isinstance(meta, dict):
                    continue
                cli_id = str(meta.get("cliSessionId") or "")
                transcript = index.get(cli_id, "") if cli_id else ""
                created = _ms(meta.get("createdAt"))
                updated = _ms(meta.get("lastActivityAt")) or created
                if not updated:
                    try:
                        updated = os.path.getmtime(path)
                    except OSError:
                        updated = 0.0
                out.append(Session(
                    kind=DESKTOP, profile=profile, id=str(meta.get("sessionId") or f[: -len(".json")]),
                    cli_id=cli_id, title=str(meta.get("title") or "").strip() or "(chưa có tiêu đề)",
                    cwd=str(meta.get("cwd") or ""), created=created or updated, updated=updated,
                    archived=bool(meta.get("isArchived")), size=_transcript_size(transcript),
                    transcript=transcript, meta_path=path))
    return out


def _ms(v) -> float:
    try:
        return float(v) / 1000 if v else 0.0
    except (TypeError, ValueError):
        return 0.0


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                return block["text"]
    return ""


def _peek(path: str) -> dict:
    """Đọc đầu (64 KB) + đuôi (256 KB) transcript — không đọc cả file (có file hàng chục MB)."""
    info = {"cwd": "", "entrypoint": "", "first_user": "", "custom_title": "", "summary": "", "created": 0.0}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(_HEAD)
            tail = b""
            if size > _HEAD:
                fh.seek(max(_HEAD, size - _TAIL))
                tail = fh.read()
    except OSError:
        return info

    def lines(chunk: bytes, skip_first: bool) -> Iterable[dict]:
        parts = chunk.split(b"\n")
        if skip_first:
            parts = parts[1:]
        for raw in parts[:-1]:  # phần sau \n cuối có thể bị cắt dở
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d

    def take(d: dict) -> None:
        if not info["cwd"] and isinstance(d.get("cwd"), str):
            info["cwd"] = d["cwd"]
        if not info["entrypoint"] and isinstance(d.get("entrypoint"), str):
            info["entrypoint"] = d["entrypoint"]
        if not info["created"] and isinstance(d.get("timestamp"), str):
            try:
                info["created"] = _dt.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        t = d.get("type")
        if t == "custom-title" and isinstance(d.get("customTitle"), str):
            info["custom_title"] = d["customTitle"]
        elif t == "summary" and isinstance(d.get("summary"), str):
            info["summary"] = d["summary"]
        elif t == "user" and not info["first_user"] and not d.get("isMeta"):
            msg = d.get("message")
            text = _text_of(msg.get("content")) if isinstance(msg, dict) else ""
            text = " ".join(text.split())
            if text and not text.startswith("<"):
                info["first_user"] = text[:80]

    for d in lines(head, False):
        take(d)
    if tail:
        for d in lines(tail, size - _TAIL > _HEAD):
            take(d)
    return info


def _list_cli(owner: str, root: str, desktop_root: bool, desktop_ids: set[str]) -> list[Session]:
    out: list[Session] = []
    proj = os.path.join(root, "projects")
    for d in _listdir(proj):
        pd = os.path.join(proj, d)
        for f in _listdir(pd):
            if not f.endswith(".jsonl"):
                continue
            stem = f[: -len(".jsonl")]
            if not _UUID_RE.match(stem):
                continue  # agent-*.jsonl (sidechain cũ) không phải session
            if desktop_root and stem in desktop_ids:
                continue
            path = os.path.join(pd, f)
            info = _peek(path)
            if desktop_root and info["entrypoint"] == "claude-desktop":
                continue  # transcript của tab Code Desktop (kể cả session đã xóa) — không phải session CLI
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            title = info["custom_title"] or info["summary"] or info["first_user"] or "(chưa có tiêu đề)"
            out.append(Session(kind=CLI, profile=owner, id=stem, cli_id=stem, title=title, cwd=info["cwd"],
                               created=info["created"] or mtime, updated=mtime, archived=False,
                               size=_transcript_size(path), transcript=path))
    return out


def list_sessions(pm, profiles: Iterable[str] | None = None, kinds: Iterable[str] = KINDS) -> list[Session]:
    """Mọi session (mới nhất trước). profiles=None → tất cả (gồm 'default' = Claude gốc)."""
    kinds = tuple(kinds)
    want = set(profiles) if profiles is not None else None
    croot = claude_dir(pm)
    index = _transcript_index(croot)
    desktop: dict[tuple, Session] = {}
    for p in desktop_profiles(pm):
        for s in _list_desktop(pm, p, index):
            # cùng session có thể nằm ở nhiều org của một profile → giữ bản hoạt động gần nhất
            cur = desktop.get(s.key)
            if cur is None or s.updated > cur.updated:
                desktop[s.key] = s
    out: list[Session] = []
    if DESKTOP in kinds:
        out += [s for s in desktop.values() if want is None or s.profile in want]
    if CLI in kinds:
        ids = {s.cli_id for s in desktop.values()}
        droot = os.path.realpath(croot)
        for owner, root in cli_locations(pm).items():
            if want is None or owner in want:
                out += _list_cli(owner, root, root == droot, ids)
    out.sort(key=lambda s: s.updated, reverse=True)
    return out


# ---- fork transcript ------------------------------------------------------------
def _relink(value, dropped: dict[str, str | None]):
    """Trỏ mọi tham chiếu tới bản ghi đã bỏ về tổ tiên còn lại; trong danh sách thì loại hẳn."""
    if isinstance(value, dict):
        return {k: _relink(v, dropped) for k, v in value.items()}
    if isinstance(value, list):
        return [_relink(v, dropped) for v in value if not (isinstance(v, str) and v in dropped)]
    if isinstance(value, str) and value in dropped:
        return dropped[value]
    return value


def _strip_record(d: dict, dropped: dict[str, str | None]) -> dict | None:
    """Bỏ thinking (chữ ký gắn với tổ chức tạo ra nó) và bản ghi request dùng để phát lại.
    Trả về bản ghi đã sửa, None nếu bỏ cả dòng."""
    if str(d.get("type", "")).startswith("api-request"):
        return None
    d = _relink(d, dropped) if dropped else d
    msg = d.get("message")
    content = msg.get("content") if d.get("type") == "assistant" and isinstance(msg, dict) else None
    if isinstance(content, list):
        kept = [b for b in content if not (isinstance(b, dict) and b.get("type") in THINKING_TYPES)]
        if not kept and content:
            if d.get("uuid"):
                dropped[d["uuid"]] = d.get("parentUuid")
            return None
        d = {**d, "message": {**msg, "content": kept}}
    return d


def _rewrite_jsonl(src: str, dst: str, old: str, new: str, strip_thinking: bool = False) -> None:
    """Chép src → dst (atomic), đổi sessionId old → new. Chỉ parse dòng cần sửa; dòng hỏng giữ nguyên;
    dòng cuối chưa có '\\n' (đang ghi dở) bị bỏ."""
    old_b = old.encode()
    dropped: dict[str, str | None] = {}
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(dst)}.", dir=os.path.dirname(dst))
    try:
        with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
            for ln in fi:
                if not ln.endswith(b"\n"):
                    break
                if strip_thinking and ln.startswith(b'{"type":"api-request'):
                    continue  # bỏ ngay, khỏi parse (những dòng này rất lớn)
                strip = strip_thinking and (
                    any(m in ln for m in _STRIP_MARKERS)
                    or bool(dropped) and (b'uuids"' in ln
                                          or any(u.decode() in dropped for u in _UUID_REF.findall(ln))))
                if strip or old_b in ln:
                    try:
                        d = json.loads(ln)
                    except ValueError:
                        d = None
                    if isinstance(d, dict):
                        out = _strip_record(d, dropped) if strip else d
                        if out is None:
                            continue
                        if out.get("sessionId") == old:
                            out = {**out, "sessionId": new}
                        if out != d:
                            ln = (json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                fo.write(ln)
        os.chmod(tmp, os.stat(src).st_mode & 0o777)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _copy_tree(src: str, dst: str) -> None:
    """Chép thư mục; trên btrfs/xfs dùng reflink (CoW, gần như tức thì, không tốn thêm đĩa)."""
    if shutil.which("cp"):
        r = subprocess.run(["cp", "-a", "--reflink=auto", "--", src, dst], capture_output=True, text=True)
        if r.returncode == 0:
            return
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, symlinks=True)


def _remove(paths: list[str]) -> None:
    for p in reversed(paths):
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                os.unlink(p)
            except OSError:
                pass


def _cli_org(root: str) -> str:
    """organizationUuid đang đăng nhập ở thư mục cấu hình CLI; "" nếu không biết."""
    home = os.path.expanduser("~/.claude")
    path = f"{home}.json" if os.path.realpath(root) == os.path.realpath(home) else os.path.join(root, ".claude.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return str(json.load(fh)["oauthAccount"]["organizationUuid"] or "")
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def fork_transcript(src_jsonl: str, dst_project_dir: str, *,
                    strip_thinking: bool = False) -> tuple[str, list[str]]:
    """Nhân bản transcript sang uuid mới trong dst_project_dir (+ thư mục kèm và file-history).
    strip_thinking: đích thuộc tổ chức khác → bỏ thinking khỏi bản sao (bản gốc giữ nguyên).
    Trả về (uuid mới, các đường dẫn đã tạo). Lỗi giữa chừng → dọn mọi thứ đã tạo."""
    old = os.path.basename(src_jsonl)[: -len(".jsonl")]
    new = str(uuid.uuid4())
    src_root = os.path.dirname(os.path.dirname(os.path.dirname(src_jsonl)))
    dst_root = os.path.dirname(os.path.dirname(dst_project_dir))
    created: list[str] = []
    try:
        if not os.path.isdir(dst_project_dir):
            os.makedirs(dst_project_dir)
            created.append(dst_project_dir)
        dst = os.path.join(dst_project_dir, f"{new}.jsonl")
        _rewrite_jsonl(src_jsonl, dst, old, new, strip_thinking)
        created.append(dst)
        side = src_jsonl[: -len(".jsonl")]
        if os.path.isdir(side):
            nside = os.path.join(dst_project_dir, new)
            _copy_tree(side, nside)
            created.append(nside)
            for j in Path(nside).rglob("*.jsonl"):
                if j.is_file() and not j.is_symlink():
                    _rewrite_jsonl(str(j), str(j), old, new, strip_thinking and "tool-results" not in j.parts)
        fh = os.path.join(src_root, "file-history", old)
        if os.path.isdir(fh):
            nfh = os.path.join(dst_root, "file-history", new)
            os.makedirs(os.path.dirname(nfh), exist_ok=True)
            _copy_tree(fh, nfh)
            created.append(nfh)
    except BaseException:
        _remove(created)
        raise
    return new, created


# ---- sổ ghi & họ session ---------------------------------------------------------
class Ledger:
    """Các lần chép: {"links": [{"kind", "src": [profile, id], "dst": [profile, id], "at"}]}."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path else config_home() / "session-sync.json"
        self._lock = threading.Lock()
        self.links: list[dict] = self._load()

    def _load(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for ln in raw.get("links", []) if isinstance(raw, dict) else []:
            try:
                kind, src, dst = ln["kind"], ln["src"], ln["dst"]
                if kind in KINDS and len(src) == 2 and len(dst) == 2:
                    out.append({"kind": kind, "src": [str(src[0]), str(src[1])],
                                "dst": [str(dst[0]), str(dst[1])], "at": str(ln.get("at", ""))})
            except (KeyError, TypeError):
                continue
        return out

    def reload(self) -> None:
        with self._lock:
            self.links = self._load()

    def add(self, kind: str, src: tuple[str, str], dst: tuple[str, str]) -> None:
        with self._lock:
            links = self._load()  # gộp với thay đổi của tiến trình khác (GUI + CLI)
            links.append({"kind": kind, "src": list(src), "dst": list(dst),
                          "at": _dt.datetime.now().isoformat(timespec="seconds")})
            atomic_write_text(self.path, json.dumps({"version": 1, "links": links}, indent=1, ensure_ascii=False)
                              + "\n", mode=0o600)
            self.links = links


class Families:
    """Union-find: session nối với nhau qua sổ ghi, hoặc cùng transcript gốc (cùng cliSessionId — profile
    clone đầy đủ / hai org trong một profile)."""

    def __init__(self, kind: str, sessions: list[Session], ledger: Ledger) -> None:
        self.parent: dict[tuple, tuple] = {}
        self.kind = kind
        for s in sessions:
            if s.kind != kind:
                continue
            node = (s.profile, s.id)
            self._add(node)
            if s.cli_id:
                self._union(node, ("#cli", s.cli_id))
        for ln in ledger.links:
            if ln["kind"] == kind:
                self._union(tuple(ln["src"]), tuple(ln["dst"]))
        self._profiles: dict[tuple, set[str]] = {}
        for node in self.parent:
            if node[0] != "#cli":
                self._profiles.setdefault(self.find(node), set()).add(node[0])

    def _add(self, n: tuple) -> None:
        self.parent.setdefault(n, n)

    def find(self, n: tuple) -> tuple:
        self._add(n)
        root = n
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[n] != root:
            self.parent[n], n = root, self.parent[n]
        return root

    def _union(self, a: tuple, b: tuple) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def root(self, s: Session) -> tuple:
        return self.find((s.profile, s.id))

    def profiles_having(self, s: Session) -> set[str]:
        return set(self._profiles.get(self.root(s), {s.profile}))


def already_in(pm, session: Session, dst: str, ledger: Ledger, sessions: list[Session] | None = None) -> bool:
    """Profile đích đã có session này (bản gốc / bản sao, kể cả bản sao đã bị xóa)?"""
    all_s = sessions if sessions is not None else list_sessions(pm, kinds=(session.kind,))
    return dst in Families(session.kind, all_s, ledger).profiles_having(session)


# ---- chép ---------------------------------------------------------------------
def _check_space(path: str, need: int) -> None:
    p = path
    while p and not os.path.exists(p):
        p = os.path.dirname(p)
    try:
        free = shutil.disk_usage(p or "/").free
    except OSError:
        return
    want = int(need * 1.1) + (1 << 20)
    if free < want:
        raise SessionError(f"Không đủ dung lượng trống: cần ~{human_size(want)}, còn {human_size(free)}.")


def copy_session(pm, session: Session, dst: str, *, ledger: Ledger, allow_running: bool = False) -> Session:
    """Fork session sang profile dst. Desktop: TargetRunning nếu đích đang mở (trừ khi allow_running)."""
    if not session.can_copy:
        raise SessionError("Không tìm thấy transcript của session này nên không thể chép.")
    if session.kind == DESKTOP:
        return _copy_desktop(pm, session, dst, ledger, allow_running)
    if session.kind == CLI:
        return _copy_cli(pm, session, dst, ledger)
    raise SessionError(f"Loại session không hợp lệ: {session.kind}")


def _copy_desktop(pm, session: Session, dst: str, ledger: Ledger, allow_running: bool) -> Session:
    if dst == session.profile:
        raise SessionError("Profile đích trùng profile nguồn.")
    if dst not in desktop_profiles(pm):
        raise SessionError(f"Không có profile '{dst}'.")
    tdir = _desktop_target_dir(pm, dst)
    if not tdir:
        raise SessionError(f"Profile '{dst}' chưa có dữ liệu tab Code. Hãy mở Claude Desktop của profile này, "
                           "vào tab Code một lần rồi thử lại.")
    if not allow_running and is_running(pm, dst):
        raise TargetRunning(dst)
    try:
        with open(session.meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError) as e:
        raise SessionError(f"Không đọc được metadata của session: {e}") from e
    proj_dir = os.path.dirname(session.transcript)
    _check_space(proj_dir, session.size)
    # <data>/claude-code-sessions/<account>/<org>/local_*.json
    strip = os.path.basename(os.path.dirname(session.meta_path)) != os.path.basename(tdir)
    new, created = fork_transcript(session.transcript, proj_dir, strip_thinking=strip)
    try:
        lid = f"local_{uuid.uuid4()}"
        m = dict(meta)
        m.update(sessionId=lid, cliSessionId=new, lastAssistantCliSessionId=new)
        m.update({k: (list(v) if isinstance(v, list) else v) for k, v in RESET_FIELDS.items()})
        for k in DROP_FIELDS:
            m.pop(k, None)
        out = os.path.join(tdir, f"{lid}.json")
        atomic_write_text(out, json.dumps(m, ensure_ascii=False), mode=0o600)
        created.append(out)
        ledger.add(DESKTOP, (session.profile, session.id), (dst, lid))
    except BaseException:
        _remove(created)
        raise
    transcript = os.path.join(proj_dir, f"{new}.jsonl")
    return dataclasses.replace(session, profile=dst, id=lid, cli_id=new, transcript=transcript, meta_path=out)


def _copy_cli(pm, session: Session, dst: str, ledger: Ledger) -> Session:
    locs = cli_locations(pm)
    if dst not in locs:
        owner = cli_owner(pm, dst)
        if owner == dst:
            raise SessionError(f"Profile '{dst}' chưa dùng Claude Code CLI — đăng nhập CLI cho profile này trước.")
        raise SessionError(f"Claude Code CLI của '{dst}' dùng chung thư mục với profile khác — hãy chép vào "
                           f"'{owner}'.")
    src_root = os.path.dirname(os.path.dirname(os.path.dirname(session.transcript)))
    if os.path.realpath(src_root) == locs[dst]:
        raise SessionError("Profile đích dùng cùng thư mục CLI với nguồn.")
    proj_dir = os.path.join(locs[dst], "projects", os.path.basename(os.path.dirname(session.transcript)))
    _check_space(locs[dst], session.size)
    org = _cli_org(src_root)
    new, created = fork_transcript(session.transcript, proj_dir,
                                   strip_thinking=not org or org != _cli_org(locs[dst]))
    try:
        ledger.add(CLI, (session.profile, session.id), (dst, new))
    except BaseException:
        _remove(created)
        raise
    transcript = os.path.join(proj_dir, f"{new}.jsonl")
    return dataclasses.replace(session, profile=dst, id=new, cli_id=new, transcript=transcript)


# ---- đồng bộ tất cả -------------------------------------------------------------
@dataclasses.dataclass
class SyncItem:
    session: Session
    dst: str


@dataclasses.dataclass
class SyncPlan:
    items: list[SyncItem] = dataclasses.field(default_factory=list)
    total_bytes: int = 0
    skipped_running: list[str] = dataclasses.field(default_factory=list)  # Desktop đang mở → bỏ qua
    unready: list[str] = dataclasses.field(default_factory=list)  # chưa từng mở tab Code
    to_stop: list[str] = dataclasses.field(default_factory=list)  # cần dừng trước khi chép (stop_running)


def plan_sync(pm, *, ledger: Ledger, profiles: Iterable[str] | None = None, kinds: Iterable[str] = KINDS,
              include_archived: bool = False, stop_running: bool = False) -> SyncPlan:
    """Mỗi họ session: chép bản mới nhất sang mọi profile tham gia chưa có họ đó."""
    kinds = tuple(kinds)
    want = list(profiles) if profiles is not None else None
    all_s = list_sessions(pm, kinds=kinds)
    plan = SyncPlan()
    skipped: set[str] = set()
    unready: set[str] = set()
    to_stop: set[str] = set()
    for kind in kinds:
        universe = desktop_profiles(pm) if kind == DESKTOP else list(cli_locations(pm))
        part = [p for p in universe if want is None or p in want]
        if len(part) < 2:
            continue
        fam = Families(kind, all_s, ledger)
        groups: dict[tuple, list[Session]] = {}
        for s in all_s:
            if s.kind == kind:
                groups.setdefault(fam.root(s), []).append(s)
        state: dict[str, str] = {}
        for p in part:
            if kind == DESKTOP:
                state[p] = "unready" if not _desktop_target_dir(pm, p) else ("running" if is_running(pm, p) else "")
            else:
                state[p] = ""
        for members in groups.values():
            cands = [s for s in members if s.profile in part and s.can_copy and (include_archived or not s.archived)]
            if not cands:
                continue
            rep = max(cands, key=lambda s: s.updated)
            have = fam.profiles_having(rep)
            for t in part:
                if t in have:
                    continue
                st = state[t]
                if st == "unready":
                    unready.add(t)
                elif st == "running" and not stop_running:
                    skipped.add(t)
                else:
                    if st == "running":
                        to_stop.add(t)
                    plan.items.append(SyncItem(rep, t))
    plan.items.sort(key=lambda i: (i.session.kind, i.dst, -i.session.updated))
    plan.total_bytes = sum(i.session.size for i in plan.items)
    plan.skipped_running, plan.unready, plan.to_stop = sorted(skipped), sorted(unready), sorted(to_stop)
    return plan


def run_sync(pm, plan: SyncPlan, *, ledger: Ledger,
             progress: Callable[[int, int, SyncItem | None], None] | None = None,
             cancel: threading.Event | None = None) -> tuple[list[Session], list[tuple[SyncItem, str]]]:
    """Chép theo kế hoạch. Không dừng profile nào (người gọi dừng plan.to_stop trước). Lỗi từng mục không làm
    hỏng cả lượt."""
    ok: list[Session] = []
    errors: list[tuple[SyncItem, str]] = []
    n = len(plan.items)
    for i, item in enumerate(plan.items):
        if cancel is not None and cancel.is_set():
            break
        if progress:
            progress(i, n, item)
        try:
            ok.append(copy_session(pm, item.session, item.dst, ledger=ledger))
        except (SessionError, OSError) as e:
            errors.append((item, str(e)))
    if progress:
        progress(n, n, None)
    return ok, errors
