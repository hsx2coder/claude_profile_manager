#!/usr/bin/env bash
# build.sh — đóng gói Claude Profile Manager vào dist/
#
#   ./build.sh                 build tất cả: binary (.pyz) + .rpm + .deb
#   ./build.sh binary|rpm|deb  build một (hoặc vài) loại
#   ./build.sh --no-test       bỏ qua unit test + lint
#   ./build.sh --clean         xóa build/ và dist/ rồi thoát
#
# Binary = Python zipapp chạy được trực tiếp (cần runtime GTK4/libadwaita của hệ thống — xem prepare.sh).
# Gói .rpm/.deb là noarch/all; phụ thuộc được khai báo để dnf/apt tự kéo về.
set -euo pipefail

ROOT=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
cd "$ROOT"
NAME=claude-profile-manager
APPID=io.github.claudepm.ProfileManager
APPDIR=/usr/share/$NAME
BUILD=$ROOT/build
DIST=$ROOT/dist

c_info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
c_ok()   { printf '\033[1;32m ✔\033[0m %s\n' "$*"; }
c_warn() { printf '\033[1;33m !\033[0m %s\n' "$*" >&2; }
die()    { printf '\033[1;31m ✘\033[0m %s\n' "$*" >&2; exit 1; }

TARGETS=()
RUN_TESTS=1
for arg in "$@"; do
  case "$arg" in
    binary|rpm|deb) TARGETS+=("$arg") ;;
    all) TARGETS=(binary rpm deb) ;;
    --no-test) RUN_TESTS=0 ;;
    --clean) rm -rf "$BUILD" "$DIST"; c_ok "Đã xóa build/ và dist/"; exit 0 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Tham số không hợp lệ: $arg (xem --help)" ;;
  esac
done
EXPLICIT=1
if [[ ${#TARGETS[@]} -eq 0 ]]; then TARGETS=(binary rpm deb); EXPLICIT=0; fi
want() { local t; for t in "${TARGETS[@]}"; do [[ $t == "$1" ]] && return 0; done; return 1; }

command -v python3 >/dev/null || die "Thiếu python3 — chạy ./prepare.sh"
VERSION=$(python3 -c 'import re; print(re.search(r"^VERSION\s*=\s*\"([^\"]+)\"", open("claude_profile_manager/__init__.py").read(), re.M).group(1))')
[[ $VERSION =~ ^[0-9]+(\.[0-9]+)*$ ]] || die "VERSION không hợp lệ: '$VERSION'"
DATE=$(date -u +%Y-%m-%d)
c_info "$NAME $VERSION → $DIST"

# Thiếu công cụ: build tất cả thì bỏ qua loại đó (cảnh báo), chỉ định rõ thì dừng.
need_tool() {  # need_tool <target> <tool>
  command -v "$2" >/dev/null && return 0
  [[ $EXPLICIT -eq 1 ]] && die "Thiếu '$2' để build $1 — chạy ./prepare.sh"
  c_warn "Thiếu '$2' — bỏ qua $1 (chạy ./prepare.sh để cài)"
  return 1
}
SKIPPED=()
if want rpm && ! need_tool rpm rpmbuild; then SKIPPED+=(rpm); fi
if want deb && ! need_tool deb dpkg-deb; then SKIPPED+=(deb); fi
skipped() { local t; for t in "${SKIPPED[@]}"; do [[ $t == "$1" ]] && return 0; done; return 1; }

# ---- 1. kiểm tra mã nguồn -----------------------------------------------------
if [[ $RUN_TESTS -eq 1 ]]; then
  c_info "Unit test"
  if ! TEST_OUT=$(python3 -m unittest discover -s tests -q 2>&1); then
    printf '%s\n' "$TEST_OUT" | tail -n 40 >&2
    die "Unit test lỗi"
  fi
  c_ok "$(printf '%s\n' "$TEST_OUT" | grep -E '^Ran ' || true)"
  if command -v ruff >/dev/null; then LINT=(ruff); elif command -v uvx >/dev/null; then LINT=(uvx ruff); else LINT=(); fi
  if [[ ${#LINT[@]} -gt 0 ]]; then
    c_info "Lint (${LINT[*]} --select F,E9)"
    "${LINT[@]}" check --quiet --select F,E9 claude_profile_manager tests tools || die "Lint lỗi"
    c_ok "Lint sạch"
  fi
fi

# ---- 2. thư mục nguồn sạch (không __pycache__) ---------------------------------
rm -rf "$BUILD"
SRC=$BUILD/src/$NAME-$VERSION
mkdir -p "$SRC" "$DIST"
tar -C "$ROOT" --exclude='__pycache__' --exclude='*.pyc' -cf - \
  claude_profile_manager data packaging README.md | tar -C "$SRC" -xf -
sed -i "s|@APPDIR@|$APPDIR|g" "$SRC/packaging/$NAME.launcher"
sed -i "s|@VERSION@|$VERSION|g; s|@DATE@|$DATE|g" "$SRC/packaging/$APPID.metainfo.xml"

validate_meta() {
  if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$SRC/packaging/$APPID.desktop" || die "File .desktop không hợp lệ"
    c_ok "desktop-file-validate"
  fi
  if command -v appstreamcli >/dev/null; then
    if appstreamcli validate --no-net --pedantic "$SRC/packaging/$APPID.metainfo.xml" >"$BUILD/appstream.log" 2>&1; then
      c_ok "appstreamcli validate"
    else
      c_warn "appstreamcli có cảnh báo (xem $BUILD/appstream.log)"
    fi
  fi
}
validate_meta

BUILT=()

# ---- 3. binary: Python zipapp ---------------------------------------------------
if want binary; then
  c_info "Binary (zipapp)"
  PYZ_DIR=$BUILD/pyz
  mkdir -p "$PYZ_DIR"
  cp -a "$SRC/claude_profile_manager" "$SRC/data" "$PYZ_DIR/"
  cat >"$PYZ_DIR/__main__.py" <<'PY'
import sys

from claude_profile_manager.__main__ import main

sys.exit(main())
PY
  OUT=$DIST/$NAME-$VERSION.pyz
  python3 -m zipapp "$PYZ_DIR" -o "$OUT" -p /usr/bin/python3 -c
  install -m755 "$OUT" "$DIST/$NAME"
  chmod 755 "$OUT"
  got=$("$DIST/$NAME" --version) || die "Binary không chạy được"
  c_ok "$got  →  dist/$NAME  (bản có số phiên bản: dist/$(basename "$OUT"))"
  BUILT+=("$DIST/$NAME" "$OUT")
fi

# ---- 4. rpm ------------------------------------------------------------------------
if want rpm && ! skipped rpm; then
  c_info "Gói RPM"
  # rpmbuild không chịu được khoảng trắng trong _topdir (thư mục dự án có dấu cách) → dùng thư mục tạm.
  TOP=$(mktemp -d "${TMPDIR:-/tmp}/cpm-rpm.XXXXXX")
  trap 'rm -rf "$TOP"' EXIT
  mkdir -p "$TOP"/{SOURCES,SPECS,BUILD,RPMS,SRPMS}
  tar -C "$BUILD/src" -czf "$TOP/SOURCES/$NAME-$VERSION.tar.gz" "$NAME-$VERSION"
  CHLOG_DATE=$(LC_ALL=C date -u '+%a %b %d %Y')
  sed "s|@VERSION@|$VERSION|g; s|@CHANGELOG_DATE@|$CHLOG_DATE|g" \
    "$SRC/packaging/$NAME.spec.in" >"$TOP/SPECS/$NAME.spec"
  cp "$TOP/SPECS/$NAME.spec" "$BUILD/$NAME.spec"
  if ! rpmbuild --define "_topdir $TOP" -bb "$TOP/SPECS/$NAME.spec" >"$BUILD/rpmbuild.log" 2>&1; then
    tail -n 30 "$BUILD/rpmbuild.log" >&2
    die "rpmbuild lỗi (log đầy đủ: $BUILD/rpmbuild.log)"
  fi
  for f in "$TOP"/RPMS/noarch/*.rpm; do
    cp "$f" "$DIST/"
    BUILT+=("$DIST/$(basename "$f")")
    c_ok "dist/$(basename "$f")"
  done
fi

# ---- 5. deb ----------------------------------------------------------------------------
if want deb && ! skipped deb; then
  c_info "Gói DEB"
  DEBV=$VERSION-1
  R=$BUILD/deb/${NAME}_${DEBV}_all
  mkdir -p "$R/DEBIAN" "$R$APPDIR" "$R/usr/bin" "$R/usr/share/applications" \
           "$R/usr/share/icons/hicolor/scalable/apps" "$R/usr/share/metainfo" "$R/usr/share/doc/$NAME"
  cp -a "$SRC/claude_profile_manager" "$SRC/data" "$R$APPDIR/"
  install -m755 "$SRC/packaging/$NAME.launcher" "$R/usr/bin/$NAME"
  install -m644 "$SRC/packaging/$APPID.desktop" "$R/usr/share/applications/$APPID.desktop"
  install -m644 "$SRC/data/claude-profile-manager.svg" "$R/usr/share/icons/hicolor/scalable/apps/$APPID.svg"
  install -m644 "$SRC/packaging/$APPID.metainfo.xml" "$R/usr/share/metainfo/$APPID.metainfo.xml"
  install -m644 "$SRC/README.md" "$R/usr/share/doc/$NAME/README.md"
  cat >"$R/usr/share/doc/$NAME/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: $NAME
Files: *
Copyright: beheoxinh
License: MIT
EOF
  find "$R" -type d -exec chmod 755 {} +
  find "$R" -type f ! -path "$R/usr/bin/*" -exec chmod 644 {} +
  SIZE=$(du -sk --exclude=DEBIAN "$R" | cut -f1)
  cat >"$R/DEBIAN/control" <<EOF
Package: $NAME
Version: $DEBV
Section: utils
Priority: optional
Architecture: all
Maintainer: beheoxinh <beheoxinh@localhost>
Installed-Size: $SIZE
Depends: python3 (>= 3.11), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.7), python3-pil
Recommends: gir1.2-vte-3.91, xdg-utils, desktop-file-utils
Description: Manage multiple Claude Desktop and Claude Code CLI profiles
 GTK4/libadwaita app that creates, clones and manages isolated Claude Desktop
 profiles, routes claude:// sign-in links and keeps a separate Claude Code CLI
 login per profile.
EOF
  OUT=$DIST/${NAME}_${DEBV}_all.deb
  dpkg-deb --root-owner-group -Zxz --build "$R" "$OUT" >/dev/null
  BUILT+=("$OUT")
  c_ok "dist/$(basename "$OUT")"
fi

# ---- 6. tổng kết ----------------------------------------------------------------------
[[ ${#BUILT[@]} -gt 0 ]] || die "Không build được gì"
(cd "$DIST" && sha256sum "${BUILT[@]##*/}" >SHA256SUMS)
c_info "Kết quả (dist/):"
for f in "${BUILT[@]}"; do printf '   %-48s %s\n' "${f##*/}" "$(du -h "$f" | cut -f1)"; done
[[ ${#SKIPPED[@]} -eq 0 ]] || c_warn "Đã bỏ qua: ${SKIPPED[*]}"
echo "   Cài nhanh lên máy này: ./install.sh"
