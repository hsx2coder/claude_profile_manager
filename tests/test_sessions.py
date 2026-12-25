"""Kiểm thử chép/đồng bộ session (sandbox, không chạm dữ liệu thật).

Chạy: python3 -m unittest tests.test_sessions -v
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import mimeapps, route_guard, sessions  # noqa: E402
from src.config import MetaStore, Settings  # noqa: E402
from src.profiles import ProfileManager  # noqa: E402

CWD = "/work/proj a"
SLUG = "-work-proj-a"


def sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        r = Path(self.tmp.name)
        self.root = r
        self.claude = r / "home/.claude"
        self.claude.mkdir(parents=True)
        self.s = Settings(
            dummy_root=str(r / "dummy"), app_dir=str(r / "apps"), desktop_dir=str(r / "Desktop"),
            icon_dir=str(r / "icons/hicolor/256x256/apps"), mimeapps=str(r / "mimeapps.list"),
            default_data_dir=str(r / "config-Claude"), launcher=str(r / "bin/claude-profile-launch"),
            appid_so=str(r / "lib/none.so"), cli_root=str(r / "cli"), wrapper_dir=str(r / "bin"),
            claude_desktop_bin="/bin/true", desktop_claude_dir=str(self.claude), route_guard_seconds=0,
        )
        self.store = MetaStore(r / "profiles.json")
        self.pm = ProfileManager(self.s, self.store)
        self.ledger = sessions.Ledger(r / "session-sync.json")
        for p in ("a", "b", "c"):
            os.makedirs(self.pm.data_dir(p))
            self.store.set(p, self.store.get(p))
        self.running = mock.patch.object(sessions, "is_running", return_value=False)
        self.running.start()

    def tearDown(self) -> None:
        self.running.stop()
        self.tmp.cleanup()

    # ---- dựng dữ liệu --------------------------------------------------
    def code_dir(self, profile: str, acct: str = "acct", org: str = "org") -> Path:
        base = self.s.default_data_dir if profile == "default" else self.pm.data_dir(profile)
        d = Path(base) / "claude-code-sessions" / acct / org
        d.mkdir(parents=True, exist_ok=True)
        return d

    def transcript(self, cli_id: str, root: Path | None = None, extra: str = "", title: str = "") -> Path:
        d = (root or self.claude) / "projects" / SLUG
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{cli_id}.jsonl"
        rows = [line({"type": "user", "sessionId": cli_id, "cwd": CWD, "entrypoint": "claude-desktop",
                      "message": {"role": "user", "content": "xin chào thế giới"}}),
                line({"type": "assistant", "sessionId": cli_id, "message": {"content": "chào"}})]
        if title:
            rows.append(line({"type": "custom-title", "customTitle": title, "sessionId": cli_id}))
        p.write_text("".join(rows) + extra, encoding="utf-8")
        return p

    def desktop_session(self, profile: str, title: str = "Phiên A", *, cli_id: str = "", archived: bool = False,
                        with_transcript: bool = True, activity: int = 1_800_000_000_000, **dirs) -> dict:
        cli_id = cli_id or str(uuid.uuid4())
        lid = f"local_{uuid.uuid4()}"
        meta = {"sessionId": lid, "cliSessionId": cli_id, "lastAssistantCliSessionId": cli_id, "cwd": CWD,
                "title": title, "createdAt": activity - 1000, "lastActivityAt": activity, "isArchived": archived,
                "model": "m", "remoteMcpServersConfig": [{"x": 1}], "promptAppendSnapshot": {"a": 1},
                "toolSurfaceSnapshot": {"b": 2}, "startedFromEnvironmentId": "env", "remoteControlAutoEligible": True,
                "steeredByRemoteClient": True, "interruptedAwaitingPerson": {"p": 1}}
        path = self.code_dir(profile, **dirs) / f"{lid}.json"
        path.write_text(json.dumps(meta), encoding="utf-8")
        os.chmod(path, 0o600)
        if with_transcript and not (self.claude / "projects" / SLUG / f"{cli_id}.jsonl").exists():
            self.transcript(cli_id)
        return meta

    def cli_session(self, profile: str, rows: list[dict], name: str = "") -> Path:
        cfg = Path(self.s.cli_root) / profile
        d = cfg / "projects" / SLUG
        d.mkdir(parents=True, exist_ok=True)
        sid = name or str(uuid.uuid4())
        p = d / f"{sid}.jsonl"
        p.write_text("".join(line({"sessionId": sid, **r}) for r in rows), encoding="utf-8")
        return p

    def find(self, kind: str, profile: str, **kw) -> list[sessions.Session]:
        out = [s for s in sessions.list_sessions(self.pm, kinds=(kind,)) if s.profile == profile]
        return [s for s in out if all(getattr(s, k) == v for k, v in kw.items())]


class ForkTests(Sandbox):
    def test_fork_rewrites_session_id(self):
        old = str(uuid.uuid4())
        src = self.transcript(old, extra='not json {\n' + line({"type": "x", "sessionId": None})
                              + '{"type":"partial","sessionId":"' + old)
        before = sha(str(src))
        new, created = sessions.fork_transcript(str(src), str(src.parent))
        self.assertNotEqual(new, old)
        self.assertEqual(sha(str(src)), before)
        out = (src.parent / f"{new}.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(out), 4)  # dòng dở bị bỏ
        self.assertEqual(json.loads(out[0])["sessionId"], new)
        self.assertEqual(json.loads(out[0])["message"]["content"], "xin chào thế giới")
        self.assertEqual(json.loads(out[1])["sessionId"], new)
        self.assertEqual(out[2], "not json {")
        self.assertIsNone(json.loads(out[3])["sessionId"])
        self.assertIn(str(src.parent / f"{new}.jsonl"), created)

    def test_fork_copies_sidecar_and_file_history(self):
        old = str(uuid.uuid4())
        src = self.transcript(old)
        side = src.parent / old / "subagents"
        side.mkdir(parents=True)
        (side / "a.jsonl").write_text(line({"sessionId": old, "t": 1}), encoding="utf-8")
        (src.parent / old / "tool-results").mkdir()
        (src.parent / old / "tool-results" / "r.txt").write_text("kết quả", encoding="utf-8")
        fh = self.claude / "file-history" / old
        fh.mkdir(parents=True)
        (fh / "abc@v1").write_text("snap", encoding="utf-8")
        new, created = sessions.fork_transcript(str(src), str(src.parent))
        nested = json.loads((src.parent / new / "subagents" / "a.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(nested["sessionId"], new)
        self.assertEqual((src.parent / new / "tool-results" / "r.txt").read_text(encoding="utf-8"), "kết quả")
        self.assertEqual((self.claude / "file-history" / new / "abc@v1").read_text(), "snap")
        self.assertEqual(json.loads((side / "a.jsonl").read_text())["sessionId"], old)  # nguồn giữ nguyên
        self.assertIn(str(self.claude / "file-history" / new), created)


class ThinkingTests(Sandbox):
    def rows(self, cid: str) -> tuple[list[str], str]:
        """Transcript dạng thật: user → thinking → text+thinking, kèm bản ghi phát lại request."""
        u, th, tx = (str(uuid.uuid4()) for _ in range(3))
        think = {"type": "thinking", "thinking": "", "signature": "sig"}
        rows = [
            {"type": "user", "uuid": u, "parentUuid": None, "message": {"role": "user", "content": "hỏi"}},
            {"type": "assistant", "uuid": th, "parentUuid": u, "message": {"content": [think]}},
            {"type": "assistant", "uuid": tx, "parentUuid": th,
             "message": {"content": [think, {"type": "text", "text": "đáp"}]}},
            {"type": "api-request-blob", "message": {"role": "assistant", "content": [think]}},
            {"type": "last-prompt", "leafUuid": th},
        ]
        return [line({"sessionId": cid, **r}) for r in rows], u

    def copy_to(self, dst_org: str) -> tuple[list[dict], str]:
        cid = str(uuid.uuid4())
        rows, user_uuid = self.rows(cid)
        src = self.transcript(cid)
        src.write_text("".join(rows), encoding="utf-8")
        self.desktop_session("a", cli_id=cid)
        self.code_dir("b", org=dst_org)
        out = sessions.copy_session(self.pm, self.find("desktop", "a")[0], "b", ledger=self.ledger)
        self.assertEqual(src.read_text(encoding="utf-8"), "".join(rows))  # nguồn giữ nguyên
        return [json.loads(x) for x in Path(out.transcript).read_text(encoding="utf-8").splitlines()], user_uuid

    def test_other_org_strips_thinking_and_relinks(self):
        got, user_uuid = self.copy_to("org-khac")
        self.assertEqual([r["type"] for r in got], ["user", "assistant", "last-prompt"])
        self.assertEqual(got[1]["parentUuid"], user_uuid)
        self.assertEqual(got[2]["leafUuid"], user_uuid)
        self.assertEqual(got[1]["message"]["content"], [{"type": "text", "text": "đáp"}])

    def test_same_org_keeps_thinking(self):
        got, _ = self.copy_to("org")
        self.assertEqual(len(got), 5)
        self.assertEqual(got[1]["message"]["content"][0]["type"], "thinking")


class ListTests(Sandbox):
    def test_list_desktop_fields(self):
        meta = self.desktop_session("a", "Tiêu đề", archived=True, activity=1_800_000_123_000)
        self.desktop_session("a", "Không transcript", with_transcript=False)
        (self.code_dir("a") / "local_broken.json").write_text("{hỏng", encoding="utf-8")
        got = {s.title: s for s in self.find("desktop", "a")}
        self.assertEqual(set(got), {"Tiêu đề", "Không transcript"})
        s = got["Tiêu đề"]
        self.assertEqual((s.id, s.cli_id, s.cwd), (meta["sessionId"], meta["cliSessionId"], CWD))
        self.assertAlmostEqual(s.updated, 1_800_000_123.0)
        self.assertTrue(s.archived and s.can_copy and s.size > 0)
        self.assertFalse(got["Không transcript"].can_copy)

    def test_same_session_in_two_orgs_listed_once(self):
        meta = self.desktop_session("a", "Cũ", activity=1_000_000)
        dup = dict(meta, title="Mới", lastActivityAt=2_000_000)
        (self.code_dir("a", org="org2") / f"{meta['sessionId']}.json").write_text(json.dumps(dup))
        self.assertEqual([s.title for s in self.find("desktop", "a")], ["Mới"])

    def test_list_cli_titles(self):
        self.cli_session("a", [{"type": "user", "cwd": CWD, "message": {"role": "user", "content": "x" * 100}}])
        self.cli_session("a", [{"type": "user", "cwd": CWD, "message": {"role": "user", "content": "hỏi"}},
                               {"type": "summary", "summary": "Tóm tắt"}])
        self.cli_session("a", [{"type": "user", "cwd": CWD, "message": {"role": "user", "content": "hỏi"}},
                               {"type": "custom-title", "customTitle": "Cũ"},
                               {"type": "custom-title", "customTitle": "Mới"}])
        self.cli_session("a", [{"type": "user", "message": {"content": "agent"}}], name="agent-1234")
        titles = sorted(s.title for s in self.find("cli", "a"))
        self.assertEqual(titles, sorted(["x" * 80, "Tóm tắt", "Mới"]))
        self.assertTrue(all(s.cwd == CWD for s in self.find("cli", "a")))

    def test_list_cli_content_blocks(self):
        self.cli_session("b", [{"type": "user", "cwd": CWD,
                                "message": {"role": "user", "content": [{"type": "text", "text": "khối văn bản"}]}}])
        self.assertEqual([s.title for s in self.find("cli", "b")], ["khối văn bản"])

    def test_default_cli_hides_desktop_transcripts(self):
        self.desktop_session("a")
        orphan = str(uuid.uuid4())
        self.transcript(orphan)  # transcript Desktop không còn metadata (session đã xóa)
        cli_only = str(uuid.uuid4())
        p = self.claude / "projects" / SLUG / f"{cli_only}.jsonl"
        p.write_text(line({"type": "user", "sessionId": cli_only, "cwd": CWD, "entrypoint": "cli",
                           "message": {"content": "từ CLI"}}), encoding="utf-8")
        self.assertEqual([s.cli_id for s in self.find("cli", "default")], [cli_only])

    def test_cli_locations_skip_unused(self):
        self.assertEqual(set(sessions.cli_locations(self.pm)), {"default"})  # chưa profile nào dùng CLI
        os.makedirs(Path(self.s.cli_root) / "b")
        self.assertEqual(set(sessions.cli_locations(self.pm)), {"default", "b"})

    def test_cli_locations_dedup(self):
        shared = str(self.root / "sharedcli")
        os.makedirs(shared)
        for p in ("b", "c"):
            self.store.update(p, cli={"mode": "custom", "custom_dir": shared})
        locs = sessions.cli_locations(self.pm)
        self.assertEqual(locs["b"], os.path.realpath(shared))
        self.assertNotIn("c", locs)
        self.assertEqual(locs["default"], os.path.realpath(self.claude))
        self.store.update("a", cli={"mode": "shared"})
        self.assertNotIn("a", sessions.cli_locations(self.pm))


class CopyTests(Sandbox):
    def test_copy_desktop_metadata(self):
        self.desktop_session("a", "Chép tôi")
        older = self.code_dir("b", "acct2", "org-old")
        (older / "local_old.json").write_text("{}", encoding="utf-8")
        os.utime(older / "local_old.json", (1, 1))
        newer = self.code_dir("b", "acct2", "org-new")
        (newer / "local_new.json").write_text("{}", encoding="utf-8")
        src = self.find("desktop", "a")[0]
        out = sessions.copy_session(self.pm, src, "b", ledger=self.ledger)
        self.assertEqual(os.path.dirname(out.meta_path), str(newer))
        m = json.loads(Path(out.meta_path).read_text())
        self.assertRegex(m["sessionId"], r"^local_[0-9a-f-]{36}$")
        self.assertNotEqual(m["sessionId"], src.id)
        self.assertEqual(m["cliSessionId"], m["lastAssistantCliSessionId"])
        self.assertNotEqual(m["cliSessionId"], src.cli_id)
        self.assertTrue((self.claude / "projects" / SLUG / f"{m['cliSessionId']}.jsonl").is_file())
        self.assertEqual(m["remoteMcpServersConfig"], [])
        self.assertNotIn("promptAppendSnapshot", m)
        self.assertNotIn("toolSurfaceSnapshot", m)
        self.assertIsNone(m["startedFromEnvironmentId"])
        self.assertIs(m["remoteControlAutoEligible"], False)
        self.assertIs(m["steeredByRemoteClient"], False)
        self.assertIsNone(m["interruptedAwaitingPerson"])
        self.assertEqual((m["title"], m["cwd"]), ("Chép tôi", CWD))
        self.assertEqual(os.stat(out.meta_path).st_mode & 0o777, 0o600)
        self.assertEqual(len(self.ledger.links), 1)

    def test_copy_desktop_requires_code_tab(self):
        self.desktop_session("a")
        with self.assertRaisesRegex(sessions.SessionError, "tab Code"):
            sessions.copy_session(self.pm, self.find("desktop", "a")[0], "c", ledger=self.ledger)

    def test_copy_desktop_running_target(self):
        self.desktop_session("a")
        self.code_dir("b")
        src = self.find("desktop", "a")[0]
        with mock.patch.object(sessions, "is_running", return_value=True):
            with self.assertRaises(sessions.TargetRunning):
                sessions.copy_session(self.pm, src, "b", ledger=self.ledger)
            sessions.copy_session(self.pm, src, "b", ledger=self.ledger, allow_running=True)
        self.assertEqual(len(self.find("desktop", "b")), 1)

    def test_copy_cli(self):
        src_path = self.cli_session("a", [{"type": "user", "cwd": CWD, "message": {"content": "hi"}}])
        src = self.find("cli", "a")[0]
        with self.assertRaisesRegex(sessions.SessionError, "chưa dùng Claude Code CLI"):
            sessions.copy_session(self.pm, src, "b", ledger=self.ledger)
        os.makedirs(Path(self.s.cli_root) / "b")
        out = sessions.copy_session(self.pm, src, "b", ledger=self.ledger)
        self.assertEqual(os.path.dirname(out.transcript), str(Path(self.s.cli_root) / "b" / "projects" / SLUG))
        self.assertEqual(json.loads(Path(out.transcript).read_text())["sessionId"], out.id)
        self.assertTrue(src_path.is_file())

    def test_copy_to_same_location_rejected(self):
        self.desktop_session("a")
        with self.assertRaises(sessions.SessionError):
            sessions.copy_session(self.pm, self.find("desktop", "a")[0], "a", ledger=self.ledger)

    def test_copy_rollback(self):
        self.desktop_session("a")
        self.code_dir("b")
        src = self.find("desktop", "a")[0]
        before = sorted(os.listdir(self.claude / "projects" / SLUG))
        with mock.patch.object(sessions, "atomic_write_text", side_effect=OSError("đĩa lỗi")):
            with self.assertRaises(OSError):
                sessions.copy_session(self.pm, src, "b", ledger=self.ledger)
        self.assertEqual(sorted(os.listdir(self.claude / "projects" / SLUG)), before)
        self.assertEqual(self.ledger.links, [])

    def test_copy_no_space(self):
        self.desktop_session("a")
        self.code_dir("b")
        src = self.find("desktop", "a")[0]
        with mock.patch.object(sessions.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(1, 1, 0)):
            with self.assertRaisesRegex(sessions.SessionError, "dung lượng"):
                sessions.copy_session(self.pm, src, "b", ledger=self.ledger)


class SyncTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        for p in ("a", "b", "c"):
            self.code_dir(p)

    def plan(self, **kw) -> sessions.SyncPlan:
        return sessions.plan_sync(self.pm, ledger=self.ledger, kinds=("desktop",),
                                  profiles=kw.pop("profiles", ["a", "b", "c"]), **kw)

    def test_sync_idempotent_no_back_copy(self):
        self.desktop_session("a", "X")
        p = self.plan()
        self.assertEqual(sorted(i.dst for i in p.items), ["b", "c"])
        self.assertGreater(p.total_bytes, 0)
        ok, errors = sessions.run_sync(self.pm, p, ledger=self.ledger)
        self.assertEqual((len(ok), errors), (2, []))
        self.assertEqual(self.plan().items, [])
        self.assertEqual([s.title for s in self.find("desktop", "b")], ["X"])

    def test_sync_no_resurrect(self):
        self.desktop_session("a", "X")
        sessions.run_sync(self.pm, self.plan(), ledger=self.ledger)
        copied = self.find("desktop", "b")[0]
        os.remove(copied.meta_path)
        (Path(copied.meta_path).parent / ("deleted_" + copied.id[len("local_"):])).write_text("1")
        self.assertEqual(self.plan().items, [])

    def test_sync_same_cli_id_is_one_family(self):
        cid = str(uuid.uuid4())
        self.desktop_session("a", "X", cli_id=cid)
        self.desktop_session("b", "X (clone)", cli_id=cid)
        self.assertEqual(sorted(i.dst for i in self.plan().items), ["c"])

    def test_sync_picks_newest_member(self):
        cid = str(uuid.uuid4())
        self.desktop_session("a", "cũ", cli_id=cid, activity=1_000)
        self.desktop_session("b", "mới", cli_id=cid, activity=2_000)
        items = self.plan().items
        self.assertEqual([(i.session.profile, i.dst) for i in items], [("b", "c")])

    def test_sync_skips_running_archived_unready(self):
        self.desktop_session("a", "X")
        self.desktop_session("a", "Lưu trữ", archived=True)
        os.makedirs(self.pm.data_dir("d"))
        self.store.set("d", self.store.get("d"))
        with mock.patch.object(sessions, "is_running", side_effect=lambda _pm, p: p == "b"):
            p = self.plan(profiles=["a", "b", "c", "d"])
            self.assertEqual([(i.session.title, i.dst) for i in p.items], [("X", "c")])
            self.assertEqual(p.skipped_running, ["b"])
            self.assertEqual(p.unready, ["d"])
            p2 = self.plan(profiles=["a", "b", "c"], include_archived=True, stop_running=True)
        self.assertEqual(sorted((i.session.title, i.dst) for i in p2.items),
                         [("Lưu trữ", "b"), ("Lưu trữ", "c"), ("X", "b"), ("X", "c")])
        self.assertEqual(p2.to_stop, ["b"])

    def test_sync_cli(self):
        self.cli_session("a", [{"type": "user", "cwd": CWD, "message": {"content": "hi"}}])
        p = sessions.plan_sync(self.pm, ledger=self.ledger, kinds=("cli",), profiles=["a", "b"])
        self.assertEqual(p.items, [])  # b chưa dùng CLI → không tạo thư mục cấu hình cho nó
        os.makedirs(Path(self.s.cli_root) / "b")
        p = sessions.plan_sync(self.pm, ledger=self.ledger, kinds=("cli",), profiles=["a", "b"])
        self.assertEqual([i.dst for i in p.items], ["b"])
        sessions.run_sync(self.pm, p, ledger=self.ledger)
        p = sessions.plan_sync(self.pm, ledger=self.ledger, kinds=("cli",), profiles=["a", "b"])
        self.assertEqual(p.items, [])

    def test_ledger_survives_corrupt_file(self):
        Path(self.ledger.path).write_text("{hỏng", encoding="utf-8")
        self.assertEqual(sessions.Ledger(self.ledger.path).links, [])


class RouteGuardTests(Sandbox):
    def test_restores_stolen_route(self):
        mimeapps.set_default(self.s.mimeapps, "claude-auth-dispatcher.desktop", [])

        def steal():
            time.sleep(0.2)
            mimeapps.set_default(self.s.mimeapps, "claude-b.desktop", [])

        t = threading.Thread(target=steal)
        t.start()
        restored = route_guard.watch(self.s.mimeapps, "claude-auth-dispatcher.desktop", "claude-b.desktop",
                                     [], seconds=1.0, interval=0.05)
        t.join()
        self.assertTrue(restored)
        self.assertEqual(mimeapps.get_default(self.s.mimeapps), "claude-auth-dispatcher.desktop")

    def test_ignores_other_change(self):
        mimeapps.set_default(self.s.mimeapps, "claude-auth-dispatcher.desktop", [])
        mimeapps.set_default(self.s.mimeapps, "claude-c.desktop", [])
        restored = route_guard.watch(self.s.mimeapps, "claude-auth-dispatcher.desktop", "claude-b.desktop",
                                     [], seconds=0.2, interval=0.05)
        self.assertFalse(restored)
        self.assertEqual(mimeapps.get_default(self.s.mimeapps), "claude-c.desktop")

    def test_spawn_disabled(self):
        self.assertIsNone(route_guard.spawn(self.s, "x.desktop", "y.desktop", []))


class CliCommandTests(Sandbox):
    def test_cli_sessions_sync_dry_run(self):
        from src import __main__ as entry
        for p in ("a", "b", "c"):
            self.code_dir(p)
        self.desktop_session("a", "X")
        buf = io.StringIO()
        with mock.patch.object(entry, "_pm", return_value=self.pm), \
                mock.patch.object(sessions, "Ledger", return_value=self.ledger), redirect_stdout(buf):
            rc = entry.main(["sessions", "sync", "--kind", "desktop", "--profiles", "a,b,c", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("Sẽ chép 2", buf.getvalue())
        self.assertEqual(len(self.find("desktop", "b")), 0)

    def test_cli_sessions_list_json(self):
        self.desktop_session("a", "X")
        buf = io.StringIO()
        from src import __main__ as entry
        with mock.patch.object(entry, "_pm", return_value=self.pm), redirect_stdout(buf):
            rc = entry.main(["sessions", "list", "--kind", "desktop", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual([d["title"] for d in data], ["X"])


if __name__ == "__main__":
    unittest.main()
