# Session Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chép (fork) session tab Code Desktop và session Claude Code CLI giữa các profile bằng nút, kéo-thả, và "Đồng bộ tất cả".

**Architecture:** Lõi thuần Python `sessions.py` (quét, fork transcript, chép metadata, sổ ghi họ session, kế hoạch đồng bộ) không phụ thuộc GTK; `route_guard.py` giữ route `claude://` sau khi mở profile; UI thêm trang Sessions + dialog đồng bộ; CLI thêm nhóm lệnh `sessions`.

**Tech Stack:** Python ≥ 3.11 stdlib, GTK4 + libadwaita ≥ 1.7 (PyGObject), unittest.

**Spec:** `docs/superpowers/specs/2026-12-23-session-sync-design.md`

## Global Constraints

- Không thêm phụ thuộc mới. Không sửa file nguồn (transcript, metadata, thư mục kèm của session nguồn).
- Mọi ghi đều atomic (`.tmp`/mkstemp + `os.replace`); metadata Desktop quyền `0600`.
- Test chỉ chạy trong sandbox `tempfile`; không test nào ghi vào `~/.claude`, `~/.claude-dummy`, `~/.config` thật.
- Không hồi sinh session đã xóa ở đích; "Đồng bộ tất cả" chạy nhiều lần không chép trùng, không chép ngược.
- Đích Desktop đang chạy: chép thủ công → hỏi; `sync` → mặc định bỏ qua; `--stop-running` / ô trong dialog để dừng trước.
- Chữ hiển thị tiếng Việt, theo giọng các trang hiện có.
- Thư mục dự án không phải git repo → bước "Commit" thay bằng chạy toàn bộ test.

## Review Focus

1. Transcript đang được ghi dở (dòng cuối chưa có `\n`) → bản fork bỏ dòng dở, không lỗi.
2. Transcript rất lớn (thật: 90 MB) → `list_sessions` không đọc cả file (chỉ đọc đầu 64 KB + đuôi 256 KB); fork chỉ parse dòng chứa id cũ.
3. Profile đích chưa từng mở tab Code → lỗi rõ "mở tab Code một lần", `sync` liệt kê profile đó thay vì hỏng cả lượt.
4. Profile clone đầy đủ / hai org trong một profile chứa metadata cùng `cliSessionId` → coi là cùng họ, không chép trùng.
5. Đĩa không đủ chỗ → báo lỗi trước khi ghi; lỗi giữa chừng → dọn file đã tạo (rollback).

---

### Task 1: Settings mới + lõi quét & fork (`sessions.py`)

**Files:**
- Modify: `claude_profile_manager/config.py` (Settings: `desktop_claude_dir: str = ""` → mặc định `~/.claude`; `route_guard_seconds: int = 30`)
- Modify: `claude_profile_manager/processes.py` (`find_default_pids(desktop_bin: str) -> list[int]`)
- Create: `claude_profile_manager/sessions.py`
- Test: `tests/test_sessions.py`

**Interfaces — Produces:**
- `class SessionError(Exception)`; `class TargetRunning(SessionError)` (thuộc tính `profile`).
- `@dataclass Session(kind, profile, id, cli_id, title, cwd, created: float, updated: float, archived: bool, size: int, transcript: str, meta_path: str)`; `key -> tuple[str,str,str]` = `(kind, profile, id)`; `can_copy -> bool` = transcript tồn tại.
- `DESKTOP = "desktop"`, `CLI = "cli"`.
- `desktop_profiles(pm) -> list[str]` = `["default"] + pm.discover()`; `desktop_data_dir(pm, profile) -> str`.
- `cli_locations(pm) -> dict[str, str]` profile→realpath config dir, gộp theo realpath (chủ = `"default"` nếu trùng `desktop_claude_dir`, còn lại tên nhỏ nhất).
- `list_sessions(pm, profiles=None, kinds=(DESKTOP, CLI)) -> list[Session]`.
- `fork_transcript(src_jsonl: str, dst_project_dir: str) -> tuple[str, list[str]]` (file-history lấy theo gốc của từng bên) → (uuid mới, các đường dẫn đã tạo).
- `is_running(pm, profile) -> bool` (default dùng `processes.find_default_pids`).

- [ ] **Step 1: Viết test thất bại** trong `tests/test_sessions.py` (sandbox helper `make_desktop(profile, title, cwd, lines, acct="a1", org="o1")`, `make_cli(cfgdir, lines)`):
  - `test_fork_rewrites_session_id`: mọi dòng `sessionId == old` → new; dòng `sessionId: null` giữ null; dòng `not json` giữ nguyên byte; dòng cuối không `\n` bị bỏ; sha256 nguồn không đổi.
  - `test_fork_copies_sidecar_and_file_history`: `<old>/subagents/a.jsonl` → `<new>/subagents/a.jsonl` có `sessionId` mới; `<claude>/file-history/<old>/x@v1` → `<new>/x@v1`.
  - `test_list_desktop_fields`: title, cwd, `updated == lastActivityAt/1000`, `archived`, `size > 0`, `transcript` đúng; metadata hỏng JSON → bị bỏ qua, các session khác vẫn có; thiếu transcript → `can_copy is False`.
  - `test_list_cli_titles`: ưu tiên `custom-title` cuối → `summary` → 80 ký tự message user đầu; `agent-x.jsonl` bị bỏ; trong `desktop_claude_dir`, jsonl đã có metadata Desktop không hiện thành CLI.
  - `test_cli_locations_dedup`: hai profile mode `custom` cùng thư mục → một location.
- [ ] **Step 2:** `python3 -m unittest tests.test_sessions -v` → FAIL (`No module named ...sessions`).
- [ ] **Step 3: Implement.** Fork: dòng không chứa chuỗi id cũ → ghi nguyên; dòng chứa → `json.loads`, nếu `sessionId == old` thay và `json.dumps(ensure_ascii=False, separators=(",", ":"))`. Thư mục kèm/file-history chép bằng `cp -a --reflink=auto` (fallback `shutil.copytree`), rồi viết lại `*.jsonl` lồng bên trong. Lỗi giữa chừng → xóa mọi đường dẫn đã tạo rồi raise. Tiêu đề CLI đọc đầu 64 KB + đuôi 256 KB.
- [ ] **Step 4:** chạy lại → PASS; chạy toàn bộ `python3 -m unittest discover -s tests` → OK.

### Task 2: Chép, sổ ghi họ, kế hoạch đồng bộ

**Files:** Modify `claude_profile_manager/sessions.py`; Test `tests/test_sessions.py`

**Interfaces — Consumes:** Task 1. **Produces:**
- `class Ledger(path: Path | None = None)` (mặc định `config_home()/"session-sync.json"`): `add(kind, src: tuple[str,str], dst: tuple[str,str])`, `families(sessions) -> dict[key, int]`, `members(fid) -> set[tuple[profile,id]]`, `profiles_having(fid) -> set[str]`.
- `copy_session(pm, session, dst_profile, *, ledger, allow_running=False) -> Session` (Desktop: `TargetRunning` khi đích chạy và `allow_running=False`; `SessionError` khi đích chưa có thư mục account/org, khi đĩa không đủ `size*1.1 + 1 MB`).
- `already_in(pm, session, dst_profile, ledger, sessions) -> bool`.
- `@dataclass SyncItem(session: Session, dst: str)`; `@dataclass SyncPlan(items, total_bytes, skipped_running: list[str], unready: list[str], to_stop: list[str])`.
- `plan_sync(pm, *, profiles=None, kinds=(DESKTOP, CLI), include_archived=False, stop_running=False, ledger) -> SyncPlan`.
- `run_sync(pm, plan, *, ledger, progress: Callable[[int,int,SyncItem],None] | None = None) -> tuple[list[Session], list[tuple[SyncItem, str]]]` (thành công, lỗi).

- [ ] **Step 1: Test thất bại:**
  - `test_copy_desktop_metadata`: file mới ở thư mục account/org có `local_*.json` mới nhất; `sessionId` = `local_<uuid mới>`, `cliSessionId == lastAssistantCliSessionId ==` uuid transcript mới; `remoteMcpServersConfig == []`; không còn `promptAppendSnapshot`/`toolSurfaceSnapshot`; `startedFromEnvironmentId is None`; `remoteControlAutoEligible is False`; `steeredByRemoteClient is False`; `interruptedAwaitingPerson is None`; giữ `title`, `cwd`; quyền `0o600`; ledger có 1 link.
  - `test_copy_desktop_requires_code_tab`: đích không có `claude-code-sessions/*/*` → `SessionError` chứa "tab Code".
  - `test_copy_desktop_running_target`: patch `sessions.is_running` → True: raise `TargetRunning`; `allow_running=True` → chép được.
  - `test_copy_cli`: fork sang `<cfg đích>/projects/<slug>/<new>.jsonl`.
  - `test_copy_rollback`: patch `atomic_write_text` raise OSError → không còn jsonl/thư mục mới nào.
  - `test_copy_no_space`: patch `shutil.disk_usage` free=0 → `SessionError`.
  - `test_sync_idempotent_no_back_copy`: 3 profile, A có X → sync chép sang B, C; sync lần 2 → 0 item.
  - `test_sync_no_resurrect`: sau sync, xóa bản ở B (xóa json + tạo `deleted_<uuid>`) → sync → 0 item.
  - `test_sync_same_cli_id_is_one_family`: A và B có metadata khác `sessionId` nhưng cùng `cliSessionId` → 0 item giữa A, B.
  - `test_sync_skips_running_archived_unready`: đích chạy → trong `skipped_running`; session lưu trữ không chép trừ `include_archived`; đích chưa mở tab Code → trong `unready`.
- [ ] **Step 2:** chạy → FAIL. **Step 3:** implement (họ = union-find trên link ledger + cùng `(kind, cli_id)`; bản đại diện = thành viên còn tồn tại, `can_copy`, `updated` lớn nhất). **Step 4:** PASS + toàn bộ test OK.

### Task 3: Giữ route `claude://` khi mở profile

**Files:** Create `claude_profile_manager/route_guard.py`; Modify `claude_profile_manager/profiles.py` (`launch`, `set_route`); Test `tests/test_sessions.py`

**Interfaces — Produces:**
- `route_guard.watch(mimeapps_path, before: str, launched_desktop: str, known: list[str], seconds: float, interval: float = 1.0) -> bool` (True nếu đã khôi phục).
- `route_guard.spawn(settings, before, launched_desktop, known) -> subprocess.Popen | None` (chạy `sys.executable -m claude_profile_manager.route_guard`, `PYTHONPATH` = `sys.path`, `start_new_session=True`; `route_guard_seconds <= 0` → None).
- `ProfileManager.launch(name, url="", guard_route=True)`; `ProfileManager.set_route` dừng các guard đang chạy (`self._guards`).

- [ ] **Step 1: Test:** `test_route_guard_restores_stolen`: mimeapps default `claude-auth-dispatcher.desktop`; thread ghi `claude-b.desktop` sau 0.2 s; `watch(..., seconds=1, interval=0.05)` → True, default trở lại dispatcher. `test_route_guard_ignores_other_change`: đổi sang `claude-c.desktop` (không phải profile vừa mở) → False, giữ nguyên.
- [ ] **Step 2–4:** FAIL → implement → PASS. Tests `Env` đặt `route_guard_seconds=0`.

### Task 4: CLI `sessions`

**Files:** Modify `claude_profile_manager/__main__.py`; Test `tests/test_sessions.py`

**Interfaces — Consumes:** Task 1–2.
- `sessions list [--profile P] [--kind desktop|cli] [--json]` — bảng: kind, profile, id, cập nhật, dung lượng, tiêu đề.
- `sessions copy <src-profile> <session-id> <dst-profile> [--stop-running] [--force]` — `--force` chép kể cả khi đích đã có họ; đích chạy mà không `--stop-running` → mã thoát 3 kèm hướng dẫn; `--stop-running` → dừng, chép, mở lại.
- `sessions sync [--profiles a,b] [--kind ...] [--include-archived] [--stop-running] [--dry-run]`.
- [ ] **Step 1: Test** `test_cli_sessions_sync_dry_run` (gọi `main([...])` với sandbox, kiểm tra stdout có "Sẽ chép 2" và không tạo file). **Step 2–4:** FAIL → implement → PASS.

### Task 5: UI trang Sessions, kéo-thả, dialog đồng bộ

**Files:** Create `claude_profile_manager/ui/sessions_page.py`, `claude_profile_manager/ui/sync_dialog.py`; Modify `claude_profile_manager/ui/window.py`, `claude_profile_manager/ui/common.py` (CSS kéo-thả), `tools/gui_smoke.py` (nếu có) 

**Interfaces — Consumes:** Task 1–3.
- `SessionsPage(win)`: `reload()`, `copy(session, dst)`, `lookup(key_str) -> Session | None`; mục sidebar `SESSIONS = "__sessions__"` ngay dưới Tổng quan; `MainWindow.show_sessions()`.
- Kéo row: `Gtk.DragSource` giá trị chuỗi `"kind\tprofile\tid"`; `Gtk.DropTarget(str)` trên `SidebarRow` profile → `SessionsPage.copy`.
- Luồng chép: đích = nguồn → bỏ; đích đã có họ → `confirm` "Chép thêm bản nữa?"; Desktop đích chạy → `Adw.AlertDialog` [Dừng & chép] [Chép, mở lại sau] [Hủy]; xong → `Adw.Toast` nút "Mở <profile>" (Desktop, đích đang tắt) hoặc tự mở lại khi đã dừng.
- `SyncDialog(win)`: switch theo profile (mặc định bật hết), loại session, "Gồm session đã lưu trữ" (tắt), "Dừng profile đang mở" (tắt); xem trước bằng `plan_sync` chạy nền mỗi khi đổi lựa chọn; nút "Đồng bộ" → `run_sync` với thanh tiến độ; xong → toast + log, mở lại profile đã dừng.
- [ ] **Step 1:** chạy app với HOME sandbox (`tools/gui_smoke.py` hoặc script smoke mới) — trang Sessions mở, lọc, chép qua menu, dialog đồng bộ xem trước → không traceback.
- [ ] **Step 2:** ruff `--select F,E9` sạch; toàn bộ unittest OK.

### Task 6: Hoàn thiện

- [ ] README: mục "Đồng bộ session". Design doc: đánh dấu đã triển khai.
- [ ] `./build.sh all` → test + lint + gói OK. Báo người dùng chạy lại `./install.sh`.

## Trạng thái (2026-12-23)

Đã triển khai đủ Task 1–6. E2E trên profile thật (bản cài rpm): chép `default → hungvt` 11/11 check, đã dọn bản sao + ledger. Kiểm chứng: 69 unit test, ruff `F,E9`, `tools/gui_smoke.py` 41/41,
`tools/gui_smoke_sessions.py` 25/25 (mutter headless). Thay đổi sau khi viết plan: `cli_locations` bỏ qua profile
chưa dùng CLI (thư mục cấu hình chưa tồn tại) để không tạo thư mục rỗng; icon nút đồng bộ dùng
`mail-send-receive-symbolic` (Adwaita không có `emblem-synchronizing-symbolic`).
