#!/usr/bin/env bash
# prepare.sh — cài các phụ thuộc để CHẠY và PHÁT TRIỂN Claude Profile Manager.
#
#   ./prepare.sh              runtime + công cụ build/dev (rpmbuild, dpkg-deb, appstream, ruff…)
#   ./prepare.sh --runtime    chỉ phụ thuộc để chạy app
#   ./prepare.sh --dry-run    chỉ in lệnh sẽ chạy
#   ./prepare.sh -y           không hỏi xác nhận
#
# Hỗ trợ: Fedora/RHEL (dnf), Debian/Ubuntu (apt), Arch (pacman), openSUSE (zypper).
set -euo pipefail

RUNTIME_ONLY=0
DRY_RUN=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --runtime|--runtime-only) RUNTIME_ONLY=1 ;;
    --dry-run) DRY_RUN=1 ;;
    -y|--yes) ASSUME_YES=1 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Tham số không hợp lệ: $arg (xem --help)" >&2; exit 2 ;;
  esac
done

c_info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
c_ok()   { printf '\033[1;32m ✔\033[0m %s\n' "$*"; }
c_warn() { printf '\033[1;33m !\033[0m %s\n' "$*" >&2; }
c_err()  { printf '\033[1;31m ✘\033[0m %s\n' "$*" >&2; }

SUDO=()
if [[ $EUID -ne 0 ]]; then
  if command -v sudo >/dev/null; then SUDO=(sudo); else
    c_err "Cần quyền root để cài gói nhưng không có sudo."; exit 1; fi
fi

run() {
  printf '   $ %s\n' "$*"
  [[ $DRY_RUN -eq 1 ]] || "$@"
}

# ---- danh sách gói theo distro ---------------------------------------------
# RUNTIME: Python 3.11+, PyGObject, GTK 4, libadwaita ≥ 1.7, Pillow, VTE (terminal nhúng), xdg-utils.
# DEV:     rpmbuild, dpkg-deb, desktop-file-validate, appstreamcli, zip.
# OPTIONAL: cài nếu kho có (ruff để lint).
detect_family() {
  if command -v dnf >/dev/null; then echo dnf
  elif command -v apt-get >/dev/null; then echo apt
  elif command -v pacman >/dev/null; then echo pacman
  elif command -v zypper >/dev/null; then echo zypper
  else echo unknown; fi
}

FAMILY=$(detect_family)
case "$FAMILY" in
  dnf)
    RUNTIME=(python3 python3-gobject gtk4 libadwaita python3-pillow vte291-gtk4 xdg-utils
             desktop-file-utils gtk-update-icon-cache)
    DEV=(rpm-build dpkg appstream zip)
    OPTIONAL=(ruff)
    ;;
  apt)
    RUNTIME=(python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil gir1.2-vte-3.91 xdg-utils
             desktop-file-utils gtk-update-icon-cache)
    DEV=(rpm dpkg-dev appstream zip)
    OPTIONAL=(ruff)
    ;;
  pacman)
    RUNTIME=(python python-gobject gtk4 libadwaita python-pillow vte4 xdg-utils desktop-file-utils gtk-update-icon-cache)
    DEV=(rpm-tools dpkg appstream zip)
    OPTIONAL=(ruff)
    ;;
  zypper)
    # [Chưa kiểm chứng trên openSUSE] tên typelib theo quy ước typelib-1_0-<Ns>-<ver>.
    RUNTIME=(python3 python3-gobject python3-gobject-Gdk typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1
             python3-Pillow typelib-1_0-Vte-3_91 xdg-utils desktop-file-utils gtk3-tools)
    DEV=(rpm-build dpkg appstream-glib appstream zip)
    OPTIONAL=(ruff)
    ;;
  *)
    c_err "Không nhận ra trình quản lý gói (dnf/apt/pacman/zypper). Hãy tự cài: Python 3.11+, PyGObject,"
    c_err "GTK 4, libadwaita ≥ 1.7, Pillow, VTE GTK4 (Vte 3.91); để build: rpmbuild, dpkg-deb."
    exit 1
    ;;
esac

PKGS=("${RUNTIME[@]}")
[[ $RUNTIME_ONLY -eq 1 ]] || PKGS+=("${DEV[@]}")

pkg_available() {  # gói có trong kho không (dùng cho OPTIONAL)
  case "$FAMILY" in
    dnf)    dnf -q info "$1" >/dev/null 2>&1 ;;
    apt)    apt-cache show "$1" >/dev/null 2>&1 ;;
    pacman) pacman -Si "$1" >/dev/null 2>&1 ;;
    zypper) zypper -q info "$1" 2>/dev/null | grep -q "^Name" ;;
  esac
}

install_pkgs() {
  local y=()
  case "$FAMILY" in
    dnf)
      [[ $ASSUME_YES -eq 1 ]] && y=(-y)
      run "${SUDO[@]}" dnf install "${y[@]}" "$@" ;;
    apt)
      [[ $ASSUME_YES -eq 1 ]] && y=(-y)
      run "${SUDO[@]}" apt-get install "${y[@]}" --no-install-recommends "$@" ;;
    pacman)
      [[ $ASSUME_YES -eq 1 ]] && y=(--noconfirm)
      run "${SUDO[@]}" pacman -S --needed "${y[@]}" "$@" ;;
    zypper)
      [[ $ASSUME_YES -eq 1 ]] && y=(--non-interactive)
      run "${SUDO[@]}" zypper "${y[@]}" install "$@" ;;
  esac
}

c_info "Distro: $(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-không rõ}") — dùng $FAMILY"
c_info "Chế độ: $([[ $RUNTIME_ONLY -eq 1 ]] && echo 'chỉ runtime' || echo 'runtime + phát triển/build')"

if [[ $FAMILY == apt ]]; then
  run "${SUDO[@]}" apt-get update
fi
c_info "Cài gói: ${PKGS[*]}"
install_pkgs "${PKGS[@]}"

if [[ $RUNTIME_ONLY -eq 0 ]]; then
  for p in "${OPTIONAL[@]}"; do
    if command -v "$p" >/dev/null; then c_ok "$p đã có"; continue; fi
    if pkg_available "$p"; then
      install_pkgs "$p"
    else
      c_warn "Kho không có gói '$p' — bỏ qua. Có thể dùng: uvx $p  hoặc  pipx install $p"
    fi
  done
fi

[[ $DRY_RUN -eq 1 ]] && { c_info "Dry-run: không cài gì."; exit 0; }

# ---- kiểm tra sau khi cài ----------------------------------------------------
c_info "Kiểm tra môi trường"
FAIL=0
if python3 - <<'PY'
import sys
assert sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} < 3.11"
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
v = (Adw.get_major_version(), Adw.get_minor_version())
assert v >= (1, 7), f"libadwaita {v[0]}.{v[1]} < 1.7"
import PIL
print(f"   Python {sys.version.split()[0]}, GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}, "
      f"libadwaita {v[0]}.{v[1]}, Pillow {PIL.__version__}")
PY
then c_ok "Runtime đủ để chạy app"; else c_err "Runtime chưa đủ (xem lỗi ở trên)"; FAIL=1; fi

if python3 -c 'import gi; gi.require_version("Vte", "3.91"); from gi.repository import Vte' 2>/dev/null; then
  c_ok "VTE GTK4 (terminal nhúng cho đăng nhập CLI)"
else
  c_warn "Thiếu VTE GTK4 — app vẫn chạy, đăng nhập CLI sẽ mở terminal ngoài"
fi

if [[ $RUNTIME_ONLY -eq 0 ]]; then
  for t in rpmbuild dpkg-deb desktop-file-validate appstreamcli; do
    if command -v "$t" >/dev/null; then c_ok "$t"; else c_warn "Thiếu $t"; fi
  done
  if command -v ruff >/dev/null; then c_ok "ruff"
  elif command -v uvx >/dev/null; then c_ok "ruff qua uvx"
  else c_warn "Không có ruff (lint là tùy chọn)"; fi
fi

if command -v claude-desktop >/dev/null || [[ -d /usr/lib/claude-desktop ]] || [[ -d /opt/Claude ]]; then
  c_ok "Đã thấy Claude Desktop"
else
  c_warn "Chưa thấy Claude Desktop — app cần nó để mở profile (không cài tự động)"
fi

[[ $FAIL -eq 0 ]] && c_info "Xong. Chạy thử: python3 -m claude_profile_manager  |  build: ./build.sh"
exit $FAIL
