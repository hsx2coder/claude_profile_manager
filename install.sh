#!/usr/bin/env bash
# install.sh — build rồi cài Claude Profile Manager lên máy hiện tại.
#
#   ./install.sh                  build gói hợp distro (.rpm/.deb) → cài bằng dnf/apt/zypper (sudo)
#                                 → tích hợp cho user hiện tại (popup claude://, dọn bản cài cũ)
#   ./install.sh --user           không cần root: cài binary .pyz vào ~/.local (lệnh + App Menu)
#   ./install.sh --uninstall      gỡ (thêm --user nếu đã cài kiểu --user). Dữ liệu profile được giữ nguyên.
#
# Tùy chọn: --no-dispatcher  không nhận xử lý liên kết claude:// (giữ handler hiện tại)
#           --no-build       dùng file có sẵn trong dist/ (không build lại)
#           --no-test        build không chạy unit test
#           --ask            hỏi xác nhận của dnf/apt/zypper (mặc định tự đồng ý, chỉ còn hỏi mật khẩu sudo)
set -euo pipefail

ROOT=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
cd "$ROOT"
NAME=claude-profile-manager

MODE=system
ACTION=install
DISPATCH_ARGS=()
DO_BUILD=1
BUILD_ARGS=()
ASSUME_YES=1
for arg in "$@"; do
  case "$arg" in
    --user) MODE=user ;;
    --system) MODE=system ;;
    --uninstall) ACTION=uninstall ;;
    --no-dispatcher) DISPATCH_ARGS=(--no-dispatcher) ;;
    --no-build) DO_BUILD=0 ;;
    --no-test) BUILD_ARGS+=(--no-test) ;;
    -y|--yes) ASSUME_YES=1 ;;
    --ask) ASSUME_YES=0 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Tham số không hợp lệ: $arg (xem --help)" >&2; exit 2 ;;
  esac
done

c_info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
c_ok()   { printf '\033[1;32m ✔\033[0m %s\n' "$*"; }
c_warn() { printf '\033[1;33m !\033[0m %s\n' "$*" >&2; }
die()    { printf '\033[1;31m ✘\033[0m %s\n' "$*" >&2; exit 1; }

# Tích hợp (popup claude://, App Menu, lệnh) là theo user → không chạy cả script bằng root.
[[ $EUID -ne 0 ]] || die "Đừng chạy bằng sudo/root — script tự gọi sudo khi cần cài gói."

VERSION=$(python3 -c 'import re; print(re.search(r"^VERSION\s*=\s*\"([^\"]+)\"", open("claude_profile_manager/__init__.py").read(), re.M).group(1))')
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
USER_PYZ_DIR=$DATA_HOME/$NAME
USER_PYZ=$USER_PYZ_DIR/$NAME.pyz
SYS_BIN=/usr/bin/$NAME

check_runtime() {
  python3 - <<'PY' || die "Thiếu phụ thuộc để chạy app — chạy: ./prepare.sh --runtime"
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw
assert (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 7), "cần libadwaita >= 1.7"
import PIL  # noqa: F401
PY
}

pkg_family() {
  if command -v dnf >/dev/null; then echo dnf
  elif command -v apt-get >/dev/null; then echo apt
  elif command -v zypper >/dev/null; then echo zypper
  else echo none; fi
}

stop_running_app() {
  # Bản đang mở vẫn chạy mã cũ; nhắc người dùng thay vì tự kill.
  if pgrep -f -- "-m claude_profile_manager( |$)|$NAME\.pyz( |$)" >/dev/null 2>&1; then
    c_warn "App đang mở — đóng và mở lại để dùng bản mới."
  fi
}

# ---- cài kiểu --user ----------------------------------------------------------
install_user() {
  check_runtime
  [[ $DO_BUILD -eq 0 ]] || ./build.sh binary "${BUILD_ARGS[@]}"
  [[ -f dist/$NAME-$VERSION.pyz ]] || die "Không thấy dist/$NAME-$VERSION.pyz (bỏ --no-build hoặc chạy ./build.sh binary)"
  c_info "Cài binary vào $USER_PYZ"
  mkdir -p "$USER_PYZ_DIR"
  install -m755 "dist/$NAME-$VERSION.pyz" "$USER_PYZ.tmp"
  mv -f "$USER_PYZ.tmp" "$USER_PYZ"
  c_info "Tích hợp cho user $(id -un)"
  /usr/bin/python3 "$USER_PYZ" install "${DISPATCH_ARGS[@]}"
  if [[ -x $SYS_BIN ]] && grep -q "Managed by Claude Profile Manager" "$HOME/.local/bin/$NAME" 2>/dev/null; then
    c_warn "Máy cũng có gói hệ thống $SYS_BIN — lệnh trong ~/.local/bin sẽ được ưu tiên."
  fi
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) c_warn "~/.local/bin chưa có trong PATH — mở từ App Menu hoặc thêm vào PATH." ;; esac
  stop_running_app
  c_ok "Đã cài $NAME $VERSION (user). Mở từ App Menu hoặc chạy: $NAME"
}

uninstall_user() {
  if [[ -f $USER_PYZ ]]; then
    /usr/bin/python3 "$USER_PYZ" uninstall || c_warn "Gỡ tích hợp lỗi — tiếp tục xóa binary"
    rm -f "$USER_PYZ"
    rmdir "$USER_PYZ_DIR" 2>/dev/null || true
    c_ok "Đã gỡ bản cài user. Profile và dữ liệu Claude giữ nguyên."
  else
    c_warn "Không thấy $USER_PYZ — chưa cài kiểu --user?"
  fi
}

# ---- cài gói hệ thống -------------------------------------------------------------
install_system() {
  local fam pkg y=()
  fam=$(pkg_family)
  case "$fam" in
    dnf|zypper)
      [[ $DO_BUILD -eq 0 ]] || ./build.sh rpm "${BUILD_ARGS[@]}"
      pkg=$(ls -t dist/$NAME-"$VERSION"-*.noarch.rpm 2>/dev/null | head -n1) ;;
    apt)
      [[ $DO_BUILD -eq 0 ]] || ./build.sh deb "${BUILD_ARGS[@]}"
      pkg=$(ls -t dist/${NAME}_"$VERSION"-*_all.deb 2>/dev/null | head -n1) ;;
    *)
      c_warn "Không có dnf/apt/zypper — chuyển sang cài kiểu --user"
      install_user; return ;;
  esac
  [[ -n ${pkg:-} ]] || die "Không thấy gói $VERSION trong dist/"
  pkg=$ROOT/$pkg
  c_info "Cài $(basename "$pkg") (cần sudo)"
  case "$fam" in
    dnf)
      [[ $ASSUME_YES -eq 1 ]] && y=(-y)
      if rpm -q "$NAME" >/dev/null 2>&1 && [[ $(rpm -q --qf '%{VERSION}-%{RELEASE}' "$NAME") == $(rpm -qp --qf '%{VERSION}-%{RELEASE}' "$pkg") ]]; then
        sudo dnf reinstall "${y[@]}" "$pkg"
      else
        sudo dnf install "${y[@]}" "$pkg"
      fi ;;
    zypper)
      [[ $ASSUME_YES -eq 1 ]] && y=(--non-interactive)
      sudo zypper "${y[@]}" install --allow-unsigned-rpm --force "$pkg" ;;
    apt)
      [[ $ASSUME_YES -eq 1 ]] && y=(-y)
      sudo apt-get install "${y[@]}" --reinstall "$pkg" ;;
  esac
  [[ -x $SYS_BIN ]] || die "Cài gói xong nhưng không thấy $SYS_BIN"
  c_info "Tích hợp cho user $(id -un)"
  "$SYS_BIN" install "${DISPATCH_ARGS[@]}"
  if [[ -f $USER_PYZ ]]; then
    rm -f "$USER_PYZ"; rmdir "$USER_PYZ_DIR" 2>/dev/null || true
    c_ok "Đã xóa bản .pyz cài kiểu --user trước đó"
  fi
  hash -r 2>/dev/null || true
  stop_running_app
  c_ok "Đã cài $NAME $("$SYS_BIN" --version | awk '{print $NF}') (gói hệ thống). Mở từ App Menu hoặc chạy: $NAME"
}

uninstall_system() {
  local fam y=()
  fam=$(pkg_family)
  if [[ -x $SYS_BIN ]]; then
    "$SYS_BIN" uninstall || c_warn "Gỡ tích hợp lỗi — tiếp tục gỡ gói"
  fi
  if ! { rpm -q "$NAME" >/dev/null 2>&1 || dpkg -s "$NAME" >/dev/null 2>&1; }; then
    c_warn "Gói $NAME chưa được cài"; return
  fi
  case "$fam" in
    dnf)    [[ $ASSUME_YES -eq 1 ]] && y=(-y); sudo dnf remove "${y[@]}" "$NAME" ;;
    zypper) [[ $ASSUME_YES -eq 1 ]] && y=(--non-interactive); sudo zypper "${y[@]}" remove "$NAME" ;;
    apt)    [[ $ASSUME_YES -eq 1 ]] && y=(-y); sudo apt-get remove "${y[@]}" "$NAME" ;;
    *)      die "Không có dnf/apt/zypper để gỡ gói" ;;
  esac
  c_ok "Đã gỡ gói. Profile và dữ liệu Claude giữ nguyên."
}

case "$MODE/$ACTION" in
  user/install)     install_user ;;
  user/uninstall)   uninstall_user ;;
  system/install)   install_system ;;
  system/uninstall) uninstall_system ;;
esac
