# Claude Profile Manager

App GTK4 + libadwaita để tạo, clone và quản lý nhiều profile Claude Desktop, kèm đăng nhập Claude Code CLI riêng cho từng profile. Thay thế 3 script `claude-add-profile.sh`, `claude-remove-profile.sh`, `claude-rearm-auth.sh` (các script cũ giữ nguyên, không bị sửa).

## Yêu cầu

- Python ≥ 3.11, PyGObject, GTK 4, libadwaita ≥ 1.7 (bảng phím tắt cần ≥ 1.8), Pillow
- Tùy chọn: VTE 3.91 (terminal nhúng cho đăng nhập CLI). Không có VTE → app dùng terminal ngoài (ptyxis, gnome-terminal, kgx…).
- Hạ tầng cũ vẫn dùng chung: `~/.local/bin/claude-profile-launch`, `~/.local/lib/libclaude-appid.so`, `/usr/bin/claude-desktop`.

Cài toàn bộ phụ thuộc (chạy + phát triển/build) — dnf, apt, pacman, zypper:

```bash
./prepare.sh            # thêm --runtime: chỉ phụ thuộc để chạy; --dry-run: chỉ in lệnh; -y: không hỏi
```

## Build & cài đặt

```bash
./build.sh              # unit test + lint → dist/: binary .pyz, .rpm (noarch), .deb (all), SHA256SUMS
./build.sh rpm          # chỉ một loại: binary | rpm | deb; --no-test; --clean
```

```bash
./install.sh            # build gói hợp distro → sudo dnf/apt/zypper install → tích hợp cho user
./install.sh --user     # không cần root: binary vào ~/.local/share/claude-profile-manager/, lệnh ~/.local/bin
./install.sh --uninstall          # gỡ gói (thêm --user nếu cài kiểu user); dữ liệu profile giữ nguyên
```

Tùy chọn `install.sh`: `--no-dispatcher` (không nhận `claude://`), `--no-build`, `--no-test`, `--ask` (hỏi xác nhận của trình quản lý gói; mặc định tự đồng ý, chỉ hỏi mật khẩu sudo).

| Kiểu cài | Mã app | Lệnh | App Menu / icon |
|---|---|---|---|
| Mã nguồn (`python3 -m claude_profile_manager install`) | thư mục này | `~/.local/bin/claude-profile-manager` | `~/.local/share/...` |
| `--user` (binary .pyz) | `~/.local/share/claude-profile-manager/*.pyz` | `~/.local/bin/claude-profile-manager` | `~/.local/share/...` |
| Gói rpm/deb | `/usr/share/claude-profile-manager/` | `/usr/bin/claude-profile-manager` | `/usr/share/...` |

Khi cài gói hệ thống, bước tích hợp tự xóa lệnh/mục menu/icon cũ trong `~/.local` (chỉ file do app tạo) để không che bản hệ thống; popup `claude://` vẫn cài theo user.

## Chạy

```bash
cd "/home/beheoxinh/Desktop/Claude Scripts/claude-profile" && python3 -m claude_profile_manager
```

Cài vào hệ thống (lệnh `claude-profile-manager`, mục App Menu, popup chọn profile cho `claude://`):

```bash
cd "/home/beheoxinh/Desktop/Claude Scripts/claude-profile" && python3 -m claude_profile_manager install
```

`install` sao lưu `claude-auth-dispatcher.desktop` (Zenity) thành `.desktop.bak` trước khi thay. `uninstall` gỡ tích hợp và khôi phục bản Zenity cũ. Có thể làm cả hai trong GUI: **Tùy chọn → Tích hợp**.

## Tính năng

| Nhóm | Chức năng |
|---|---|
| Profile | Tạo mới; clone từ Claude gốc hoặc profile khác (chỉ cấu hình: MCP/extension, không mang token; hoặc toàn bộ: kể cả phiên đăng nhập); nhân bản; đổi tên (chuyển data, CLI, wrapper, icon, route); sửa chữa icon/.desktop; xóa có xem trước (nút thùng rác trên header, mục "Vùng nguy hiểm" ở tab Tổng quan, menu chuột phải ở danh sách, nút thùng rác ở Bảng điều khiển, Ctrl+Delete), tùy chọn giữ dữ liệu (chuyển vào `~/.claude-dummy/.removed/<tên>-<thời điểm>`) |
| Desktop | Mở/dừng từng profile, trạng thái đang chạy (quét `/proc`), tên hiển thị, màu huy hiệu + chữ cái (xem trước icon trực tiếp), shortcut ngoài Desktop, tham số dòng lệnh thêm |
| Đăng nhập `claude://` | Định tuyến tới một profile, Claude gốc, hoặc popup chọn mỗi lần; nút "Đăng nhập Desktop ngay" (thay `claude-rearm-auth.sh`) |
| Claude Code CLI | Mỗi profile có `CLAUDE_CONFIG_DIR` riêng (`~/.claude-cli/<profile>`), dùng chung `~/.claude`, hoặc thư mục tùy chọn. Đăng nhập theo từng bước: chọn loại tài khoản (claude.ai / Console / SSO), email điền sẵn, mở trang đăng nhập trong **cửa sổ riêng tư** (Firefox `--private-window`, Chrome/Brave `--incognito`…) để chọn đúng tài khoản; app nhận liên kết qua `BROWSER`, tự hoàn tất, có nút mở lại/sao chép/dán mã. Mở phiên Claude Code; lệnh `claude-<profile>`; biến môi trường riêng; sao chép settings/CLAUDE.md/agents/commands/skills/MCP từ `~/.claude` (không bao giờ sao chép credentials) |
| Session | Trang **Sessions** (Ctrl+E) liệt kê session tab Code (Claude Desktop) và Claude Code CLI của mọi profile, nhóm theo thư mục dự án, lọc theo profile / loại / đã lưu trữ, tìm kiếm. Kéo một session thả vào profile ở thanh bên (hoặc nút sao chép) để chép sang profile đó; **Đồng bộ tất cả** (Ctrl+Shift+S) xem trước rồi chép mọi session còn thiếu. Xem mục [Đồng bộ session](#đồng-bộ-session) |
| Sao lưu | Export/Import `.tar.gz` (bỏ cache; credentials CLI chỉ khi chọn rõ) |
| Khác | Tìm kiếm, nhật ký hoạt động, phím tắt (Ctrl+N, Ctrl+F, F5, Ctrl+Return, Ctrl+T, F2, Ctrl+Delete, Ctrl+?), giao diện sáng/tối, thông báo |

## Đồng bộ session

Bản sao là **độc lập** (fork): transcript được chép với id mới, chat tiếp ở profile đích không ảnh hưởng bản gốc và
ngược lại. File của session nguồn không bao giờ bị sửa.

- **Tab Code (Desktop)**: chép metadata `claude-code-sessions/<acct>/<org>/local_<id>.json` vào profile đích và fork
  transcript trong `~/.claude/projects/` (kèm thư mục phụ và `file-history`). Profile đích phải đã mở tab Code ít
  nhất một lần. Claude Desktop chỉ đọc danh sách session lúc khởi động: nếu profile đích đang mở, app hỏi
  **Dừng & chép** (dừng, chép, tự mở lại) hoặc **Chép, mở lại sau**.
- **Claude Code CLI**: fork transcript vào `<CLAUDE_CONFIG_DIR>/projects/` của profile đích; nút terminal trên dòng
  session chạy `claude --resume <id>`. Chỉ profile đã dùng CLI (có thư mục cấu hình) mới nhận session CLI; các
  profile dùng chung một thư mục CLI được tính là một.
- **Đồng bộ tất cả**: mỗi "họ" session (bản gốc + mọi bản sao) chỉ có một bản ở mỗi profile. Bản sao được ghi vào
  `~/.config/claude-profile-manager/session-sync.json` nên session đã xóa ở một profile **không** bị chép lại. Mặc
  định bỏ qua profile Claude Desktop đang mở và session đã lưu trữ (có công tắc để bật).
- Trước khi chép, app kiểm tra dung lượng trống (cần ~110% kích thước session). Lỗi giữa chừng được dọn sạch.
- Claude Desktop tự nhận liên kết `claude://` khi khởi động. Sau khi app mở một profile, một tiến trình nhỏ canh
  `mimeapps.list` trong `route_guard_seconds` giây (mặc định 30) và trả route về như cũ nếu bị chiếm; đặt `0` để tắt.

## Ánh xạ từ script cũ

| Script cũ | Trong app |
|---|---|
| `claude-add-profile.sh <tên>` | Nút **+** / Ctrl+N, hoặc `python3 -m claude_profile_manager create <tên>` |
| `claude-remove-profile.sh <tên>` | Nút thùng rác / chuột phải → Xóa profile / Ctrl+Delete, hoặc `... remove <tên>` |
| `claude-rearm-auth.sh <tên>` | Tab Tổng quan → "Đăng nhập Desktop ngay", hoặc `... route <tên>` |
| Dispatcher Zenity | Popup GTK (`--dispatch URL`) |

## Dòng lệnh

```bash
python3 -m claude_profile_manager --help
```

Lệnh con: `list create remove repair rename route launch stop cli-status cli-login cli-logout cli-run wrapper export import install uninstall sessions`.

```bash
python3 -m claude_profile_manager sessions list [--profile P] [--kind desktop|cli] [--json]
python3 -m claude_profile_manager sessions copy <profile-nguồn> <id hoặc ≥6 ký tự đầu> <profile-đích> [--stop-running]
python3 -m claude_profile_manager sessions sync --dry-run          # xem trước
python3 -m claude_profile_manager sessions sync [--profiles a,b] [--kind desktop|cli] [--include-archived] [--stop-running]
```

`sessions copy` trả mã thoát 3 khi Claude Desktop của profile đích đang mở (thêm `--stop-running` để dừng, chép rồi
mở lại). Nếu đích đã có session này (bản gốc hoặc bản sao), lệnh dừng lại; thêm `--force` để chép thêm một bản.

`cli-login <profile> [--browser private|default|manual]` mở trang đăng nhập theo cách chọn (mặc định theo cài đặt của profile).

## Dữ liệu

| Đường dẫn | Nội dung |
|---|---|
| `~/.claude-dummy/<profile>` | Dữ liệu Claude Desktop của profile |
| `~/.claude-cli/<profile>` | Cấu hình + đăng nhập Claude Code CLI |
| `~/.claude-dummy/.removed/` | Dữ liệu của profile đã xóa với tùy chọn "Giữ lại dữ liệu" |
| `~/.config/claude-profile-manager/settings.json` | Cài đặt app |
| `~/.config/claude-profile-manager/profiles.json` | Metadata profile (quyền 0600) |
| `~/.config/claude-profile-manager/session-sync.json` | Liên kết bản gốc ↔ bản sao của session (quyền 0600) |
| `~/.local/share/applications/claude-<profile>.desktop` | Mục App Menu |
| `~/.local/bin/claude-<profile>` | Lệnh CLI (chỉ ghi đè file do app tạo) |

## Kiểm thử

```bash
cd "/home/beheoxinh/Desktop/Claude Scripts/claude-profile" && python3 -m unittest discover -s tests
```

Smoke test GUI chạy trên sandbox (cần `XDG_CONFIG_HOME` trỏ tới sandbox có `settings.json` dùng CLI giả và `claude_desktop_bin=/bin/true`; không chạy với dữ liệu thật):

```bash
XDG_CONFIG_HOME=/path/to/sandbox/config python3 tools/gui_smoke.py /path/to/out
```

Smoke test trang Sessions tự dựng sandbox riêng. Chạy trong compositor headless để chụp được ảnh kể cả khi cửa sổ bị
che:

```bash
dbus-run-session -- mutter --headless --no-x11 --wayland --wayland-display=cpm-smoke --virtual-monitor 1280x900 -- env WAYLAND_DISPLAY=cpm-smoke python3 tools/gui_smoke_sessions.py /path/to/out
```
