#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# End-to-end test of the root helpers on loop devices (no real drives are touched).
#   sudo tests/integration/loop_test.sh [btrfs] [mdadm]
# Uses a private settings file with ALLOW_LOOP=yes (honoured only when run as root without pkexec),
# never edits /etc/fstab, and cleans up after itself.
set -euo pipefail
[[ $EUID -eq 0 ]] || exec sudo -E "$0" "$@"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ADMIN="$ROOT/helpers/usbpool-admin"
STATUS="$ROOT/helpers/usbpool-status"
WORK=$(mktemp -d /var/tmp/usbpool-test.XXXXXX)
export USBPOOL_CONF="$WORK/usbpool.conf"
printf 'ALLOW_LOOP=yes\nMOUNT_OPTS_BTRFS=noatime\nMOUNT_OPTS=noatime\n' > "$USBPOOL_CONF"
SUITES=" ${*:-btrfs mdadm} "

log()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
fail() { printf '\033[31mFAIL: %s\033[0m\n' "$*"; exit 1; }
# Loop devices are found again by their backing file, so cleanup also works after a crash or Ctrl-C.
loopdev() {              # loopdev NUMBER [SIZE]: a new drive, or the same one again after unplugging it
  local img="$WORK/img$1"; [[ -e $img ]] || truncate -s "${2:-1200M}" "$img"
  losetup -f --show "$img"
}
test_loops() { losetup -l -n -O NAME,BACK-FILE | awk '$2 ~ "^/var/tmp/usbpool-test\\." {print $1}'; }

clean_test_state() {     # best effort: nothing in here may abort the script
  local m d h
  for m in $(findmnt -rn -o TARGET | grep -E '^/mnt/t_(btrfs|md)' || true); do
    btrfs balance cancel "$m" >/dev/null 2>&1 || true     # a running rebalance/replace keeps the pool busy
    btrfs replace cancel "$m" >/dev/null 2>&1 || true
    umount "$m" || umount -l "$m" || true
  done
  for d in $(test_loops); do                      # stop arrays built on test loops
    for h in /sys/block/"${d#/dev/}"/holders/md*; do
      if [[ -e $h ]]; then mdadm --stop "/dev/${h##*/}" || true; fi
    done
  done
  for d in $(test_loops); do
    mdadm --zero-superblock --force "$d" >/dev/null 2>&1 || true
    wipefs -a -q "$d" >/dev/null 2>&1 || true
    losetup -d "$d" || true
  done
  btrfs device scan --forget >/dev/null 2>&1 || true
  rmdir /mnt/t_btrfs /mnt/t_md 2>/dev/null || true
}
admin() {                # no pipe: older btrfs-progs keep it open during a scrub, so this would wait for its end
  local rc=0
  echo "\$ usbpool-admin $*"
  rm -f "$WORK/last.out"                          # a scrub may still write to the old one
  "$ADMIN" "$@" > "$WORK/last.out" 2>&1 || rc=$?
  cat "$WORK/last.out"
  return "$rc"
}
status() { "$STATUS" pool "$1"; }
field()  { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {}, {'d': d}))" "$1"; }
pool_id() { sed -n 's/^POOL_ID=//p' "$WORK/last.out"; }
old_drives() { status "$1" | field '" ".join(x["path"] for x in d["leftovers"])'; }
protected_mount() { findmnt -n -o OPTIONS --mountpoint "$1" | grep nosuid | grep -c nodev || true; }
mnt_of()  { status "$1" | field 'd["mounted_at"]'; }

cleanup() {
  local rc=$?
  set +e
  umount "$WORK/a b" 2>/dev/null
  clean_test_state
  rm -rf "$WORK"
  if [[ $rc -eq 0 ]]; then
    printf '\n\033[32mAll integration tests passed.\033[0m\n'
  else
    printf '\n\033[31mIntegration tests FAILED (exit %s). See the output above.\033[0m\n' "$rc"
  fi
  exit "$rc"
}
trap cleanup EXIT
if [[ -n $(test_loops) ]]; then
  log "Removing leftovers of an earlier test run"
  clean_test_state
  udevadm settle || true
  [[ -z $(test_loops) ]] || fail "could not remove old test loop devices: $(test_loops | tr '\n' ' ')"
fi

wait_idle_md() { mdadm --wait "$1" >/dev/null 2>&1 || true; }

# ---------------------------------------------------------------------------------------------- btrfs
if [[ $SUITES == *" btrfs "* ]]; then
  log "btrfs: create RAID1 on two drives"
  A=$(loopdev 1); B=$(loopdev 2); C=$(loopdev 3); D=$(loopdev 4)
  admin create btrfs t_btrfs raid1 raid1 no "$A" "$B"
  ID=$(pool_id); [[ -n $ID ]] || fail "no POOL_ID"
  [[ $(status "$ID" | field 'len(d["devices"])') == 2 ]] || fail "expected 2 devices"
  M=$(mnt_of "$ID"); [[ -d $M ]] || fail "not mounted"
  head -c 50M /dev/urandom > "$M/data.bin"; SUM=$(sha256sum < "$M/data.bin"); sync

  log "btrfs: programs on a pool get no root rights"
  [[ $(protected_mount "$M") == 1 ]] || fail "mounted without nosuid,nodev"
  mount -o remount,suid,dev "$M"                  # like a pool mounted by usbpool 1.2.0
  [[ $(protected_mount "$M") == 0 ]] || fail "could not prepare the test"
  admin secure "$ID"
  [[ $(protected_mount "$M") == 1 ]] || fail "secure did not add nosuid,nodev"

  log "a pool that cannot be created is refused before its drives are erased"
  mkfs.ext4 -q -F "$C"
  for bad in "mdadm t_bad raid7 ext4" "mdadm t_bad raid5 ext4" "btrfs t_bad raid7 raid1" "btrfs t_bad raid1 raid1c3"; do
    # shellcheck disable=SC2086
    if "$ADMIN" create $bad no "$C" "$D" 2>/dev/null; then fail "created: $bad"; fi
  done
  [[ $(blkid -p -s TYPE -o value "$C") == ext4 ]] || fail "the drive was erased although nothing was created"

  log "btrfs: refuses a drive that is already in the pool"
  if "$ADMIN" add "$ID" "$A" 2>/dev/null; then fail "added a member twice"; fi

  log "btrfs: refuses a drive that is not the one picked any more"
  if "$ADMIN" add "$ID" "$C@1" 2>"$WORK/seq.err"; then fail "accepted a stale sequence number"; fi
  grep -q "not the drive you picked" "$WORK/seq.err" || { cat "$WORK/seq.err"; fail "unexpected error"; }

  log "btrfs: scrub"
  admin check-start "$ID"
  for _ in $(seq 60); do status "$ID" | field 'd["check"]["fields"].get("Status")' | grep -q running || break; sleep 1; done
  status "$ID" | field 'd["check"]["fields"].get("Error summary")' | grep -q "no errors" || fail "scrub reported errors"

  log "btrfs: add a third drive and rebalance"
  admin add "$ID" "$C@$(cat "/sys/block/${C#/dev/}/diskseq")" --grow
  if "$ADMIN" replace "$ID" 2 "$D" 2>"$WORK/busy.err"; then
    btrfs balance status "$M" | grep -q "No balance found" || fail "replace started during a rebalance"
  else
    grep -q "still running" "$WORK/busy.err" || { cat "$WORK/busy.err"; fail "unexpected error while busy"; }
    echo "(replace during the rebalance was refused, as it should be)"
  fi
  if ! btrfs filesystem show "$ID" | grep -q "$D"; then   # wait for the rebalance unless replace already ran
    for _ in $(seq 300); do btrfs balance status "$M" | grep -q "No balance found" && break; sleep 1; done
    btrfs balance status "$M" | grep -q "No balance found" || fail "rebalance did not finish in 5 minutes"
  fi
  [[ $(status "$ID" | field 'len(d["devices"])') == 3 ]] || fail "expected 3 devices"

  log "btrfs: replace drive 2"
  btrfs filesystem show "$ID" | grep -q "$D" || admin replace "$ID" 2 "$D"
  for _ in $(seq 120); do btrfs replace status -1 "$M" | grep -q finished && break; sleep 1; done
  status "$ID" | field '[x["path"] for x in d["devices"]]' | grep -q "$D" || fail "replacement not in pool"

  log "btrfs: degraded mount after losing a drive"
  admin umount "$ID"
  wipefs -a -q "$C" ; btrfs device scan --forget
  admin mount-degraded "$ID"
  M=$(mnt_of "$ID"); [[ $(sha256sum < "$M/data.bin") == "$SUM" ]] || fail "data changed"
  [[ $(status "$ID" | field 'd["some_missing"]') == True ]] || fail "missing drive not reported"
  admin remove-missing "$ID"

  log "btrfs: unmounts a pool that is mounted twice, once at a path with a space"
  mkdir -p "$WORK/a b"; mount --bind "$M" "$WORK/a b"
  admin umount "$ID"
  [[ -z $(findmnt -rn -S "UUID=$ID") ]] || fail "still mounted somewhere"
  admin mount "$ID"

  log "btrfs: unmount stops a running scrub"
  head -c 300M /dev/urandom > "$M/more.bin"; sync
  # Try to slow the scrub down so it is still running; some kernels ignore this for loop devices.
  for f in /sys/fs/btrfs/"$ID"/devinfo/*/scrub_speed_max; do echo 1m > "$f" || true; done
  admin check-start "$ID"
  admin umount "$ID"                              # fails if the scrub is still running
  grep -q "Stopped the running scrub" "$WORK/last.out" ||
    echo "(the scrub had already finished, so stopping it could not be tested here; the unit tests cover it)"
  [[ -z $(findmnt -rn -S "UUID=$ID") ]] || fail "still mounted after the scrub"
  admin mount "$ID"; M=$(mnt_of "$ID")

  log "btrfs: unmount names the program that keeps the pool busy"
  ( cd "$M" && exec sleep 120 ) & HOLD=$!
  sleep 0.5
  if "$ADMIN" umount "$ID" 2>"$WORK/inuse.err"; then fail "unmounted a pool that is in use"; fi
  grep -q "in use by sleep (pid $HOLD)" "$WORK/inuse.err" || { cat "$WORK/inuse.err"; fail "did not name the program"; }
  kill "$HOLD"; wait "$HOLD" 2>/dev/null || true
  [[ $(sha256sum < "$M/data.bin") == "$SUM" ]] || fail "data changed"

  log "btrfs: a drive that was replaced while unplugged is back"
  admin umount "$ID"
  losetup -d "$D"; btrfs device scan --forget
  admin mount-degraded "$ID"
  J=$(loopdev 10 2400M)
  if "$ADMIN" replace "$ID" 7 "$J" 2>/dev/null; then fail "replaced a drive that does not exist"; fi
  admin replace "$ID" 2 "$J"
  for _ in $(seq 120); do [[ $(btrfs replace status -1 "$M") == *finished* ]] && break; sleep 1; done
  [[ -z $(old_drives "$ID") ]] || fail "a current drive is called old"
  D=$(loopdev 4); udevadm settle
  [[ $(old_drives "$ID") == "$D" ]] || fail "the old drive is not recognised while mounted"
  admin umount "$ID"
  [[ $(old_drives "$ID") == "$D" ]] || fail "the old drive is not recognised while unmounted"
  admin mount "$ID"; M=$(mnt_of "$ID")
  [[ $(status "$ID" | field '[x["path"] for x in d["devices"] if x["slot"] == 2]') == "['$J']" ]] || fail "the old drive is used"
  [[ $(sha256sum < "$M/data.bin") == "$SUM" ]] || fail "data changed"

  log "btrfs: use all of a larger replacement"
  slot2() { status "$ID" | field 'next(x["size"] for x in d["devices"] if x["slot"] == 2) >> 20'; }
  [[ $(slot2) == 1200 ]] || fail "expected the replacement to use 1200 MiB, not $(slot2)"
  admin use-full-size "$ID"
  [[ $(slot2) == 2400 ]] || fail "expected the replacement to use 2400 MiB, not $(slot2)"

  log "btrfs: erase only the old drive"
  if "$ADMIN" erase-old "$ID" "$J" 2>/dev/null; then fail "erased a current drive"; fi
  admin erase-old "$ID" "$D"
  [[ -z $(blkid -p -s TYPE -o value "$D") ]] || fail "the old drive was not erased"
  [[ -z $(old_drives "$ID") ]] || fail "the old drive is still listed"
  [[ $(sha256sum < "$M/data.bin") == "$SUM" ]] || fail "data changed"

  log "btrfs: file-manager rule"
  SUB=$(status "$ID" | field 'd["devices"][0]["sub"]')
  admin merge "$ID" "$SUB"
  grep -q "$SUB" "/etc/udev/rules.d/90-usbpool-$ID.rules" || fail "no udev rule"
  admin unmerge "$ID"

  log "btrfs: destroy (wrong name is refused)"
  if "$ADMIN" destroy "$ID" wrongname 2>/dev/null; then fail "destroy accepted a wrong name"; fi
  admin destroy "$ID" t_btrfs
  grep -q "^DRIVES=/dev/loop" "$WORK/last.out" || fail "destroy did not report the erased drives"
  if btrfs filesystem show "$ID" >/dev/null 2>&1; then fail "pool still exists"; fi
fi

# ---------------------------------------------------------------------------------------------- mdadm
if [[ $SUITES == *" mdadm "* ]]; then
  command -v mdadm >/dev/null || { echo "mdadm not installed; skipping"; exit 0; }
  log "mdadm: create RAID5 with ext4 on three drives"
  E=$(loopdev 5); F=$(loopdev 6); G=$(loopdev 7); H=$(loopdev 8); I=$(loopdev 9)
  admin create mdadm t_md raid5 ext4 no "$E" "$F" "$G"
  ID=$(pool_id); [[ -n $ID ]] || fail "no POOL_ID"
  MD=$(status "$ID" | field 'd["md_dev"]')
  wait_idle_md "$MD"
  M=$(mnt_of "$ID"); [[ -d $M ]] || fail "not mounted"
  head -c 50M /dev/urandom > "$M/data.bin"; SUM=$(sha256sum < "$M/data.bin"); sync

  [[ $(protected_mount "$M") == 1 ]] || fail "mounted without nosuid,nodev"

  log "mdadm: check"
  admin check-start "$ID"; wait_idle_md "$MD"
  [[ $(cat "/sys/block/$(basename "$(realpath "$MD")")/md/mismatch_cnt") == 0 ]] || fail "mismatches after check"

  log "mdadm: fail a drive and replace it"
  mdadm "$MD" --fail "$F" >/dev/null
  admin replace "$ID" "$F" "$H"
  wait_idle_md "$MD"
  [[ $(status "$ID" | field 'd["some_missing"]') == False ]] || fail "still degraded after replace"

  log "mdadm: erase the drive that was replaced"
  udevadm settle
  [[ $(old_drives "$ID") == "$F" ]] || fail "the old drive is not recognised"
  if "$ADMIN" erase-old "$ID" "$H" 2>/dev/null; then fail "erased a current drive"; fi
  admin erase-old "$ID" "$F"
  if mdadm --examine "$F" >/dev/null 2>&1; then fail "the old drive was not erased"; fi

  log "mdadm: stop and assemble again"
  admin umount "$ID"
  if [[ -e $MD ]]; then fail "array still running after unmount"; fi
  admin mount "$ID"
  M=$(mnt_of "$ID"); [[ $(sha256sum < "$M/data.bin") == "$SUM" ]] || fail "data changed"

  log "mdadm: grow onto a fourth drive"
  admin add "$ID" "$I" --grow
  MD=$(status "$ID" | field 'd["md_dev"]'); wait_idle_md "$MD"
  admin grow-fs "$ID"
  [[ $(status "$ID" | field 'd["total_devices"]') == 4 ]] || fail "array did not grow"

  log "mdadm: destroy while a drive is missing"
  admin umount "$ID"
  losetup -d "$G"
  admin destroy "$ID" t_md
  if mdadm --examine "$E" >/dev/null 2>&1; then fail "superblock still present"; fi

  log "mdadm: destroy what is left on the missing drive when it is back"
  G=$(loopdev 7); udevadm settle
  mdadm --incremental "$G" || true                # as udev does for a USB drive: assembled, but it cannot run
  [[ $(status "$ID" | field '[x["path"] for x in d["devices"] if not x["missing"]]') == "['$G']" ]] || fail "drive not found"
  admin destroy "$ID" t_md
  if mdadm --examine "$G" >/dev/null 2>&1; then fail "superblock still present"; fi
fi
