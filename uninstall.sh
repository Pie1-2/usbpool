#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Remove usbpool.   Run:  sudo ./uninstall.sh [--purge]
# Pools, their data, /etc/fstab lines and file-manager rules are kept, so the pools keep working
# (they just have no GUI). --purge also removes those fstab lines, udev rules, /etc/usbpool.conf and the backups
# usbpool made of /etc/fstab, after asking; the data on the drives is never touched.
set -euo pipefail
PREFIX=${PREFIX:-/usr/local}
HELPER_DIR="$PREFIX/libexec/usbpool"
[[ $EUID -eq 0 ]] || { echo "Run with sudo: sudo ./uninstall.sh"; exit 1; }
PURGE=no
[[ ${1:-} == --purge ]] && PURGE=yes

for f in /usr/share/polkit-1/actions/*.usbpool.policy; do
  [[ -e $f ]] && grep -q "$HELPER_DIR/" "$f" && rm -f "$f"
done
rm -rf "$HELPER_DIR" "$PREFIX/lib/usbpool"
rm -f "$PREFIX/bin/usbpool" "$PREFIX/share/applications/usbpool.desktop" \
      "$PREFIX/share/icons/hicolor/scalable/apps/usbpool.svg"
rm -rf /opt/usbpool

if [[ $PURGE == yes ]]; then
  echo "These will be removed (drive contents stay untouched):"
  ls /etc/udev/rules.d/90-usbpool-*.rules 2>/dev/null || true
  grep -n -A1 '^# usbpool pool ' /etc/fstab || true
  echo /etc/usbpool.conf
  ls /etc/fstab.bak-usbpool-* 2>/dev/null || true
  read -r -p "Continue? [y/N] " r
  if [[ $r =~ ^[Yy] ]]; then
    rm -f /etc/udev/rules.d/90-usbpool-*.rules /etc/usbpool.conf
    if grep -q '^# usbpool pool ' /etc/fstab; then
      backup="/etc/fstab.usbpool-uninstall.$(date +%s)"
      cp -p /etc/fstab "$backup"
      awk '/^# usbpool pool /{skip=1; next} skip{skip=0; next} {print}' /etc/fstab > /etc/fstab.tmp
      mv /etc/fstab.tmp /etc/fstab
      echo "Backup of /etc/fstab as it was: $backup"
    fi
    rm -f /etc/fstab.bak-usbpool-*
    udevadm control --reload && udevadm trigger --subsystem-match=block --action=change || true
    systemctl daemon-reload || true
  fi
fi
echo "usbpool removed.$([[ $PURGE == no ]] && echo ' Pools, fstab lines and settings were kept (use --purge to remove them).')"
