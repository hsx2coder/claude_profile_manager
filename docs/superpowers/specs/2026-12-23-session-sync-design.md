# Thiết kế: chép / đồng bộ session giữa các profile

Ngày: 2026-12-23 · Trạng thái: **đã triển khai** (xem plan `docs/superpowers/plans/2026-12-23-session-sync.md`) · App: Claude Profile Manager (`claude_profile_manager/`, GTK4 + libadwaita, Python ≥ 3.11)

## 1. Mục đích

Người dùng có nhiều profile Claude Desktop (mỗi profile là một tài khoản Claude khác nhau) và profile CLI tương ứng.
Họ muốn mang một session đang làm dở từ profile A sang profile B (ví dụ A hết quota) và **chat tiếp ở B với nguyên
ngữ cảnh**, thao tác bằng kéo-thả hoặc nút bấm, cộng một nút "Đồng bộ tất cả" để mọi profile có đủ session của nhau.

## 2. Phạm vi

Mục tiêu (người dùng đã chốt):
- Loại session: **tab Code của Claude Desktop** và **session Claude Code CLI của từng profile**.
- Kéo-thả / nút = **sao chép** (nguồn giữ nguyên). Có nút **"Đồng bộ tất cả"**.
- Cách sao chép: **bản sao độc lập (fork)** — transcript được nhân bản sang id mới, hai bên chat tiếp không ảnh hưởng nhau.

Không làm (non-goals):
- Tab Chat (claude.ai): hội thoại nằm trên server theo tài khoản, không có file local để chép.
- Đổi chéo loại: session CLI → tab Code Desktop và ngược lại.
- Đồng bộ nền tự động liên tục (chỉ chạy khi người dùng bấm).
- Chép Cowork (`local-agent-mode-sessions`) — hiện không có session nào ở đó trên máy này.

Anti-goals (coi là thất bại dù "chạy được"):
- Làm hỏng / sửa transcript hoặc metadata của profile nguồn.
- Hồi sinh session người dùng đã xóa ở profile đích.
- Chép trùng lặp khi bấm "Đồng bộ tất cả" nhiều lần, hoặc chép ngược bản sao về nguồn (A→B rồi B→A).
- Ghi vào profile đích đang chạy rồi bị Desktop ghi đè / mất.

## 3. Dữ liệu thật (đã khảo sát trên máy, chỉ đọc)

Profile Desktop = user-data-dir (`ProfileManager.data_dir(name)`, ví dụ `~/.claude-dummy/<tên>`; Claude gốc
= `Settings.default_data_dir` = `~/.config/Claude`, khóa profile `"default"`).

**Tab Code Desktop**
- Metadata: `<data_dir>/claude-code-sessions/<account-uuid>/<org-uuid>/local_<uuid>.json` (JSON object).
  Trường đã thấy: `sessionId` ("local_<uuid>"), `cliSessionId`, `lastAssistantCliSessionId`, `cwd`, `originCwd`,
  `title`, `titleSource`, `createdAt`/`lastActivityAt`/`lastFocusedAt` (ms epoch), `model`, `effort`, `isArchived`,
  `permissionMode`, `completedTurns`, `lastAssistantUuid`, `remoteMcpServersConfig` (list), `promptAppendSnapshot`,
  `toolSurfaceSnapshot`, `startedFromEnvironmentId`, `remoteControlAutoEligible`, `steeredByRemoteClient`,
  `gitAnchors`, `writtenBranches`, `shellFolders`, …
- Tombstone xóa: file `deleted_<uuid>` (13 byte, cùng thư mục). `scheduled-tasks.json`, `waiting-input` cũng ở đó.
- Mỗi profile có account/org uuid khác nhau (dungnx, hungvt, tudv, default đều khác nhau trừ default trùng account dungnx
  nhưng khác org).
- **Transcript** của mọi profile Desktop nằm chung ở `~/.claude/projects/<slug(cwd)>/<cliSessionId>.jsonl`
  (+ thư mục cùng tên `<cliSessionId>/` chứa subagent/tool-results). Mỗi dòng là JSON có `sessionId` = cliSessionId
  (vài dòng `sessionId` null). File có thể vài MB; tổng `~/.claude/projects` ≈ 1.3 GB.

**CLI theo profile**
- `cli_auth.config_dir(settings, name, meta)` → `~/.claude-cli/<tên>` (mode isolated), `~/.claude` (shared), hoặc tùy chọn.
- Session: `<config_dir>/projects/<slug(cwd)>/<uuid>.jsonl` (+ thư mục `<uuid>/`). Hiện chưa có session CLI nào.
- Khi profile dùng mode shared, thư mục CLI trùng `~/.claude` của Desktop → vẫn coi là hai danh sách riêng
  (CLI liệt kê mọi jsonl; Desktop chỉ liệt kê jsonl có metadata).

## 4. Các cách đã cân nhắc

| Cách | Ưu | Nhược | Chọn |
|---|---|---|---|
| A. Fork: nhân bản transcript sang id mới + metadata mới | Hai bên độc lập, an toàn khi cùng mở | Tốn đĩa bằng transcript | **Có** (người dùng chọn) |
| B. Liên kết chung: chỉ chép metadata, cùng cliSessionId | Không tốn đĩa, thấy tiến độ của nhau | Hai profile mở cùng lúc → transcript ghi xen; metadata lệch | Không |

## 5. Thiết kế

### 5.1 Lõi `claude_profile_manager/sessions.py` (không phụ thuộc GTK)

- `Session` dataclass: `kind` ("desktop"|"cli"), `profile`, `id` (desktop: `local_<uuid>`; cli: uuid), `cli_id`,
  `title`, `cwd`, `created`, `updated` (datetime), `archived`, `size` (byte transcript + thư mục kèm),
  `transcript` (đường dẫn, có thể thiếu), `meta_path` (desktop).
- `list_sessions(pm, profiles=None, kinds=...)`:
  - Desktop: quét mọi `local_*.json` trong `claude-code-sessions/*/*/` của mỗi profile (gồm `"default"`).
    Transcript tìm ở `<desktop_claude_dir>/projects/*/<cliSessionId>.jsonl` (`desktop_claude_dir` = setting mới,
    mặc định `~/.claude`). Thiếu transcript → vẫn liệt kê nhưng không cho chép.
  - CLI: quét `<config_dir>/projects/*/*.jsonl`. Tiêu đề lấy theo thứ tự: dòng `custom-title` cuối cùng,
    `summary`, rồi 80 ký tự đầu của message `user` đầu tiên. `cwd` lấy từ trường `cwd` của dòng đầu có nó.
  - Đọc JSON lỗi → bỏ qua file đó (ghi log), không làm hỏng cả danh sách.
- `fork_transcript(src_jsonl, dst_projects_dir) -> new_uuid`:
  - `new_uuid = uuid4()`; ghi `<dst>/<slug>/<new>.jsonl.tmp` rồi `os.replace`.
  - Từng dòng: parse JSON, nếu `sessionId == old` thì thay bằng new, dump lại (`ensure_ascii=False`,
    `separators=(",", ":")`). Dòng không parse được → giữ nguyên. Dòng cuối không có `\n` (đang ghi dở) → bỏ.
  - Thư mục kèm `<old>/` → chép sang `<new>/`, các `*.jsonl` bên trong cũng đổi `sessionId` như trên.
  - `~/.claude/file-history/<old>/` (nếu có, chỉ với transcript dưới `~/.claude`) → chép sang `<new>/`.
- `copy_desktop(pm, session, dst_profile) -> Session`:
  - Thư mục đích: `claude-code-sessions/<acct>/<org>/` của profile đích; nhiều cặp → chọn thư mục có
    `local_*.json` sửa gần nhất; không có → `SessionError("Hãy mở tab Code của profile X một lần")`.
  - Fork transcript (đích luôn là `desktop_claude_dir`), tạo metadata mới từ bản nguồn:
    `sessionId = "local_<uuid4>"`, `cliSessionId = lastAssistantCliSessionId = new_uuid`; xóa/đặt lại các trường gắn
    với tài khoản/phiên chạy: `remoteMcpServersConfig = []`, bỏ `promptAppendSnapshot`, `toolSurfaceSnapshot`,
    `startedFromEnvironmentId = None`, `remoteControlAutoEligible = False`, `steeredByRemoteClient = False`,
    `interruptedAwaitingPerson = None`. Giữ `title`, `cwd`, `model`, thời gian, `isArchived`.
    (Danh sách trường cần reset sẽ được chốt bằng thử nghiệm ở 6.1.)
  - Ghi atomic, quyền 0600 như file gốc.
- `copy_cli(pm, session, dst_profile)`: fork transcript sang `<config_dir đích>/projects/<slug>/`.
- Sổ ghi `~/.config/claude-profile-manager/session-sync.json`:
  `{"links": [{"kind", "src": [profile, id], "dst": [profile, id], "at"}]}`.
  - "Họ" (family) = các id nối với nhau qua links. Một profile **đã có** họ đó nếu có bất kỳ thành viên nào
    (còn tồn tại hoặc đã bị xóa — tức có link tới profile đó dù file không còn, hoặc có tombstone `deleted_<uuid>`).
  - `copy_*` thủ công: luôn chép (người dùng chủ động), nhưng hỏi lại nếu profile đích đã có họ đó.
  - `sync_all(pm, profiles, kinds, include_archived=False, dry_run=False) -> SyncPlan`: với mỗi họ, chép bản
    mới nhất (theo `updated`) sang mỗi profile chưa có họ đó. `dry_run` trả về danh sách + tổng dung lượng.
- Profile đích đang chạy (`processes.find_pids(data_dir)`): lõi không tự dừng; trả lỗi/cờ để UI hỏi.

### 5.2 Giao diện

- Sidebar: mục mới **"Sessions"** ngay dưới "Tổng quan".
- Trang Sessions:
  - Thanh lọc: dropdown profile ("Tất cả" + từng profile), toggle Code Desktop / CLI, ô tìm (tiêu đề, thư mục).
  - Danh sách nhóm theo thư mục dự án; mỗi row: tiêu đề, `~/thư/mục`, chip profile (màu badge profile),
    "x phút trước", dung lượng; dấu "↔ có ở: B, C" nếu họ đã có ở profile khác.
  - Row: nút menu "Sao chép sang ▸ <profile>"; với CLI thêm "Mở trong terminal" (`claude --resume <id>`
    với env profile, dùng `TerminalView` sẵn có).
  - Kéo row (Gtk.DragSource) thả lên một profile ở sidebar (Gtk.DropTarget) = sao chép sang profile đó; khi
    đang kéo, các profile hợp lệ được tô sáng.
  - Nút header "Đồng bộ tất cả…" → dialog: chọn profile tham gia (mặc định tất cả), loại session, "Gồm session đã
    lưu trữ" (tắt), xem trước "Sẽ chép N session, ~X MB" → "Đồng bộ".
  - Đích đang chạy → AlertDialog: "Profile B đang mở. Dừng, chép rồi mở lại?" [Dừng & chép] [Chép, mở lại sau] [Hủy].
  - Kết quả: toast "Đã chép 'tiêu đề' sang B" + nút "Mở B".
- Chạy nền (thread) cho quét và chép; UI cập nhật qua `GLib.idle_add`; quy tắc `defer()` cũ vẫn áp dụng.

### 5.3 Dòng lệnh

`claude-profile-manager sessions list [--profile P] [--kind desktop|cli] [--json]`
`claude-profile-manager sessions copy <profile> <session-id> <dst-profile> [--stop-running]`
`claude-profile-manager sessions sync [--profiles a,b] [--kind …] [--include-archived] [--dry-run]`

## 6. Kiểm chứng

### 6.1 Thử nghiệm bắt buộc trước khi làm UI (spike)
Trên profile thử `synctest` (clone đầy đủ từ một profile thật, xóa sau khi xong): chép 1 session Desktop vào, mở
Desktop của `synctest`, xác nhận bằng agent-desktop/screenshot rằng (1) session hiện trong tab Code, (2) mở được và
chat tiếp được, (3) transcript nguồn không đổi (so sha256), (4) Desktop đang chạy có nhận file mới không hay cần
mở lại, (5) trường nào phải reset. Kết quả ghi vào tài liệu này trước khi làm tiếp.

**Kết quả spike (2026-12-23, `synctest` clone đầy đủ từ `tudv`, đã xóa sạch sau đó):**
1. Session đã fork **hiện** trong tab Code của `synctest` sau khi mở lại Desktop — người dùng xác nhận.
2. Mở được và **chat tiếp được**: transcript fork tăng 69 → 92 dòng, mọi dòng mới mang id mới.
3. Transcript nguồn không đổi (sha256 trước/sau trùng).
4. Desktop **đang chạy không nhận** file metadata mới; phải dừng rồi mở lại. Desktop không xóa file khi thoát.
5. Desktop tự sinh lại `toolSurfaceSnapshot`, `promptAppendSnapshot`, `remoteMcpServersConfig` (theo account đích) —
   cách reset ở §5.1 là đủ.

Phát hiện phụ trong spike:
- Lỗi `processes.find_pids`: Electron ghi đè cmdline thành một chuỗi nối bằng dấu cách → trước đây chỉ bắt được
  crashpad, "Dừng" không dừng hẳn. Đã sửa (tách theo dấu cách khi chỉ có 1 đối số chứa ` --`) + test.
- Khi khởi động, Claude Desktop gọi `setAsDefaultProtocolClient` (thấy trong `app.asar`); với shim appid, tên desktop
  là `claude-<profile>.desktop` → **mở một profile có thể chiếm route `claude://`**. Spike đã gặp (route chuyển sang
  `synctest`); lệnh `create` không ghi mimeapps. [Inference] Đây là lý do `claude-rearm-auth.sh` tồn tại.

### 6.2 Test tự động (sandbox, không chạm dữ liệu thật)
- fork: id mới khắp transcript + subagent, dòng hỏng giữ nguyên, dòng dở bỏ, nguồn không đổi.
- copy_desktop: metadata mới đúng trường, thư mục account/org chọn đúng, thiếu thư mục → lỗi rõ.
- sổ ghi: sync_all 2 lần không chép trùng; A→B rồi sync không chép ngược; tombstone/xóa ở đích → không hồi sinh.
- GUI smoke: trang Sessions mở, lọc, chép qua nút menu.

## 7. Ràng buộc
- Không thêm phụ thuộc mới. Không sửa file nguồn. Mọi ghi đều atomic (`.tmp` + `os.replace`).
- Test chỉ chạy trên sandbox `XDG_CONFIG_HOME`/`HOME` giả; spike 6.1 dùng profile thử riêng.

## 8. Quyết định bổ sung (sau vòng review)

Đã kiểm chứng: cả 15 session Desktop của dungnx, hungvt, tudv, default đều có transcript trong `~/.claude/projects`.

Các quyết định do người thiết kế chốt (đánh dấu: *my call*):
- *my call* `desktop_claude_dir` là field của `Settings` (mặc định `~/.claude`); test đặt nó vào sandbox. Không test nào ghi vào `~/.claude` thật.
- *my call* Nguồn đang chạy: được phép (chỉ đọc; bỏ dòng cuối chưa có `\n`). Đích đang chạy:
  chép thủ công → hỏi (Dừng & chép / Chép, mở lại sau / Hủy); `sync` → mặc định **bỏ qua** đích đang chạy và liệt kê
  trong kết quả; dialog có ô "Dừng các profile đang mở trước khi đồng bộ" (tắt); CLI có `--stop-running`.
- Bản sao là fork (người dùng chọn), nên sau lần chép đầu, tiến độ ở A **không** tự sang B. "Đồng bộ tất cả" =
  bổ sung session còn thiếu, không cập nhật bản đã có.
- *my call* Lần đồng bộ đầu chép mọi session thiếu (đúng nghĩa "đồng bộ toàn bộ"). Dialog luôn xem trước số lượng và
  dung lượng; mặc định bỏ session đã lưu trữ.
- *my call* CLI bị xóa ở đích: chỉ có thể xảy ra với bản đã được chép (có link) → sổ ghi coi là "đã có" → không chép lại.
- *my call* Đích CLI được gộp theo đường dẫn thật (`realpath` của config dir; mode shared → `~/.claude`): hai profile cùng
  một thư mục chỉ nhận một bản.
- *my call* `default` (Claude gốc) là nguồn và đích hợp lệ, hiện trong UI là "Claude gốc"; chỉ thêm file mới, không sửa file có sẵn.
- *my call* Nếu spike 6.1 cho thấy Desktop không nhận session đã chép (kể cả sau khi mở lại): dừng phần Desktop,
  báo lại người dùng kèm bằng chứng, không tự đổi phạm vi. → Spike đạt, phần Desktop giữ nguyên.
- *my call* Vì Desktop phải mở lại mới thấy session: sau khi chép vào profile đích đang **tắt**, toast có nút
  "Mở <profile>"; đích đang **chạy** dùng luồng "Dừng & chép" rồi tự mở lại.
- *my call* Giữ route: `Profiles.launch()` ghi lại route trước khi mở; trong ~30 giây sau, nếu route bị đổi sang
  chính profile vừa mở mà người dùng không yêu cầu, đặt lại route cũ (chỉ ghi khi khác). GUI dùng `GLib.timeout`;
  CLI `launch` (thoát ngay) dùng một tiến trình con tách rời `start_new_session`. Áp dụng cho mọi lần mở.

## 9. Để người làm quyết
Bố cục chi tiết trang, cách nhóm/sắp xếp, cache kết quả quét, chữ hiển thị.
