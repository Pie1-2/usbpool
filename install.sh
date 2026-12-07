#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Install or update usbpool.   Run:  sudo ./install.sh [--venv] [--yes]
#   --venv   install PySide6 into a private virtualenv (/opt/usbpool/venv) if your distro has no package
#   --yes    do not ask questions
# Environment: PREFIX (default /usr/local), APP_ID (polkit action prefix), REPO_URL
set -euo pipefail

PREFIX=${PREFIX:-/usr/local}
APP_ID=${APP_ID:-io.github.pie1-2.usbpool}
REPO_URL=${REPO_URL:-https://github.com/Pie1-2/usbpool}
HELPER_DIR="$PREFIX/libexec/usbpool"
LIB_DIR="$PREFIX/lib/usbpool"
VENV=/opt/usbpool/venv
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WANT_VENV=no
YES=no
for a in "$@"; do
  case "$a" in
    --venv) WANT_VENV=yes ;;
    --yes|-y) YES=yes ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "Unknown option: $a"; exit 1 ;;
  esac
done

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
warn() { printf '\033[33m%s\033[0m\n' "$*"; }
die()  { printf '\033[31m%s\033[0m\n' "$*" >&2; exit 1; }
ask()  { [[ $YES == yes ]] && return 0; read -r -p "$1 [y/N] " r; [[ $r =~ ^[Yy] ]]; }

[[ $EUID -eq 0 ]] || die "Run with sudo: sudo ./install.sh"

# ------------------------------------------------------------------ dependencies
PM=""
for p in pacman apt dnf zypper; do command -v $p >/dev/null 2>&1 && { PM=$p; break; }; done
declare -A PKG
case $PM in
  pacman) PKG=([pyside6]=pyside6 [btrfs]=btrfs-progs [mdadm]=mdadm [e2fs]=e2fsprogs [xfs]=xfsprogs
               [polkit]=polkit [udisks]=udisks2 [usbutils]=usbutils); INSTALL="pacman -S --needed" ;;
  apt)    PKG=([pyside6]=python3-pyside6.qtwidgets [btrfs]=btrfs-progs [mdadm]=mdadm [e2fs]=e2fsprogs
               [xfs]=xfsprogs [polkit]=pkexec [udisks]=udisks2 [usbutils]=usbutils); INSTALL="apt install" ;;
  dnf)    PKG=([pyside6]=python3-pyside6 [btrfs]=btrfs-progs [mdadm]=mdadm [e2fs]=e2fsprogs [xfs]=xfsprogs
               [polkit]=polkit [udisks]=udisks2 [usbutils]=usbutils); INSTALL="dnf install" ;;
  zypper) PKG=([pyside6]=python3-PySide6 [btrfs]=btrfsprogs [mdadm]=mdadm [e2fs]=e2fsprogs [xfs]=xfsprogs
               [polkit]=polkit [udisks]=udisks2 [usbutils]=usbutils); INSTALL="zypper install" ;;
esac
hint() { if [[ -n $PM ]]; then echo "sudo $INSTALL ${PKG[$1]}"; else echo "install the package providing $1"; fi; }

have() { command -v "$1" >/dev/null 2>&1 || [[ -x /usr/sbin/$1 || -x /sbin/$1 ]]; }

say "Checking dependencies…"
command -v python3 >/dev/null || die "python3 is required."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is required."
for t in lsblk findmnt wipefs blockdev udevadm; do have $t || die "$t (util-linux/systemd) is required."; done
have pkexec || die "pkexec (polkit) is required: $(hint polkit)"
missing_opt=()
have mkfs.btrfs || missing_opt+=("btrfs pools: $(hint btrfs)")
have mdadm      || missing_opt+=("mdadm pools: $(hint mdadm)")
have mkfs.ext4  || missing_opt+=("ext4 on mdadm: $(hint e2fs)")
have mkfs.xfs   || missing_opt+=("xfs on mdadm: $(hint xfs)")
have udisksctl  || missing_opt+=("Eject (power off drives): $(hint udisks)")
have lsusb      || missing_opt+=("USB details in diagnostics: $(hint usbutils)")
have mkfs.btrfs || have mdadm || die "Neither btrfs-progs nor mdadm is installed. Install at least one: $(hint btrfs)"
for m in "${missing_opt[@]}"; do warn "  optional, missing — $m"; done

PYTHON=/usr/bin/python3
if [[ -x $VENV/bin/python3 ]] && "$VENV/bin/python3" -c 'import PySide6' 2>/dev/null; then
  PYTHON=$VENV/bin/python3
elif ! /usr/bin/python3 -c 'import PySide6.QtWidgets' 2>/dev/null; then
  warn "PySide6 (Qt for Python) is not installed for /usr/bin/python3."
  [[ -n $PM ]] && warn "  Distro package: $(hint pyside6)"
  if [[ $WANT_VENV == yes ]] || ask "Install PySide6 into a private virtualenv at $VENV (downloads ~200 MB from PyPI)?"; then
    python3 -m venv "$VENV" || die "Could not create a virtualenv (install python3-venv?)."
    "$VENV/bin/pip" install --quiet --upgrade pip
    "$VENV/bin/pip" install --quiet PySide6
    PYTHON=$VENV/bin/python3
  else
    die "Install PySide6 first, or rerun with --venv."
  fi
fi

# ------------------------------------------------------------------ remove files of older versions
say "Installing to $PREFIX…"
rm -f /usr/share/polkit-1/actions/org.local.usbpool.policy
rm -f "$HELPER_DIR/usbpool_common.py" "$PREFIX/lib/usbpool/usbpool_gui.py" "$PREFIX/bin/usbpool-gui"
if [[ -n ${SUDO_USER:-} ]]; then
  UHOME=$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)
  [[ -n $UHOME ]] && rm -f "$UHOME/.local/share/applications/usbpool-gui.desktop"
fi
for f in /usr/share/polkit-1/actions/*.usbpool.policy; do
  [[ -e $f && $f != "/usr/share/polkit-1/actions/$APP_ID.policy" ]] && grep -q "$HELPER_DIR/usbpool-admin" "$f" && rm -f "$f"
done

# ------------------------------------------------------------------ root helpers (root-owned: pkexec trusts them)
install -d -m 755 -o root -g root "$HELPER_DIR" "$HELPER_DIR/usbpool_root"
rm -f "$HELPER_DIR"/usbpool_root/*.py
install -m 755 -o root -g root "$SRC/helpers/usbpool-status" "$SRC/helpers/usbpool-admin" "$HELPER_DIR/"
install -m 644 -o root -g root "$SRC"/helpers/usbpool_root/*.py "$HELPER_DIR/usbpool_root/"
sed -e "s|@APP_ID@|$APP_ID|g" -e "s|@HELPER_DIR@|$HELPER_DIR|g" -e "s|@REPO_URL@|$REPO_URL|g" \
  "$SRC/data/usbpool.policy.in" > "/usr/share/polkit-1/actions/$APP_ID.policy"
chmod 644 "/usr/share/polkit-1/actions/$APP_ID.policy"

# ------------------------------------------------------------------ settings (/etc/usbpool.conf)
CONF=/etc/usbpool.conf
if [[ -f $CONF ]] && ! grep -q '^MOUNT_OPTS_BTRFS=' $CONF; then
  # Settings from usbpool-gui 0.x: keep the btrfs mount options, drop pool-specific lines.
  old_opts=$(sed -n 's/^MOUNT_OPTS=//p' $CONF | tail -1)
  cp -p $CONF "$CONF.0x-backup"
  sed "s|@HELPER_DIR@|$HELPER_DIR|" "$SRC/data/usbpool.conf" > $CONF
  [[ -n $old_opts ]] && sed -i "s|^MOUNT_OPTS_BTRFS=.*|MOUNT_OPTS_BTRFS=$old_opts|" $CONF
  say "Converted $CONF to the new format (old copy: $CONF.0x-backup)."
elif [[ ! -f $CONF ]]; then
  sed "s|@HELPER_DIR@|$HELPER_DIR|" "$SRC/data/usbpool.conf" > $CONF
fi
chmod 644 $CONF

# ------------------------------------------------------------------ GUI
rm -rf "$LIB_DIR/usbpool"
install -d -m 755 "$LIB_DIR/usbpool"
install -m 644 "$SRC"/src/usbpool/*.py "$LIB_DIR/usbpool/"
sed -i -e "s|^APP_ID = .*|APP_ID = \"$APP_ID\"|" -e "s|^REPO_URL = .*|REPO_URL = \"$REPO_URL\"|" \
  -e "s|\"/usr/local/libexec/usbpool\"|\"$HELPER_DIR\"|" "$LIB_DIR/usbpool/config.py"
install -d -m 755 "$PREFIX/bin"
cat > "$PREFIX/bin/usbpool" <<EOF
#!/bin/sh
PYTHONPATH="$LIB_DIR\${PYTHONPATH:+:\$PYTHONPATH}" exec $PYTHON -m usbpool "\$@"
EOF
chmod 755 "$PREFIX/bin/usbpool"
install -D -m 644 "$SRC/data/usbpool.desktop" "$PREFIX/share/applications/usbpool.desktop"
install -D -m 644 "$SRC/data/usbpool.svg" "$PREFIX/share/icons/hicolor/scalable/apps/usbpool.svg"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$PREFIX/share/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$PREFIX/share/icons/hicolor" 2>/dev/null || true

say "Installed. Start \"USB Pool\" from the app menu, or run: usbpool"
