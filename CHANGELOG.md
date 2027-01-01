# Changelog

## 1.2.1 — 2027-01-01

Fixes for the problems found in an independent test on Debian 13 with simulated USB sticks.

### Safety
- Pools are mounted with `nosuid,nodev`, like other USB drives. Before, a program on a pool made by someone else
  could get root rights. This also works with an existing `/etc/usbpool.conf`. For pools that are already in
  `/etc/fstab`, the app shows **Turn on protection**.
- The root helper checks everything about a new pool, an added drive or a replacement before it erases any drive.
  Before, a wrong RAID level, for example, was only refused afterwards. The app itself never sent such a request.
- A prepared link on a pool can no longer make the app overwrite one of your files when it saves drive names.

### Added
- A drive that was replaced or removed while it was unplugged, and is plugged in again, is recognised as an old
  drive of the pool, with a button to erase it.
- After replacing a drive of a btrfs pool with a larger one, **Use full size** makes the extra space usable.

### Fixed
- A btrfs pool could not be mounted ("mount failed with exit code 32") while a drive that had been replaced was
  plugged in again. Mounting at boot can still fail until the old drive is unplugged or erased.
- The pool list showed a green dot for a pool with a missing drive, unless that pool was selected.
- An mdadm array that is assembled but not running, for example with only one of its drives connected, can be
  mounted degraded or destroyed. Before, the app said that none of its drives were connected.
- Unmounting failed with "still in use by btrfs" in the first seconds after starting a scrub, with the btrfs tools
  of Ubuntu 24.04. usbpool now stops such a scrub as well.
- When the password prompt is cancelled, the create wizard opens again with everything still filled in.
- usbpool keeps only the first and the four newest backups of `/etc/fstab`; `uninstall.sh --purge` removes them all.
- README: the package list for Debian and Ubuntu was missing `pkexec`.

## 1.2.0 — 2026-12-19

### Added
- Running scrubs, checks, rebalances and replacements are easy to see: in the status badge, the pool list and
  the window title, with a blue progress box that says to keep the drives plugged in. They show up as soon as
  they start, and a message appears when one has ended.
- A drive that was unplugged while the pool was mounted and is plugged in again is recognised. btrfs cannot take
  it back while mounted, so the app offers **Remount**: unmount, mount again and scrub.
- A pool whose drives were all unplugged while it was mounted is recognised. It shows as "Drives unplugged"
  with Unmount (or Remount once the drives are back), and Import lists it instead of hiding it.

### Changed
- Unmount and Eject stop a running scrub (and pause a rebalance, which btrfs continues at the next mount)
  after asking. Before, the unmount failed with "target is busy".
- When something keeps a pool busy, the error names the programs, for example `dolphin (pid 1234)`.
- Forget offers to unmount a mounted pool. Before, it stayed mounted but disappeared from the list.
- Error counters: btrfs keeps them until they are reset, so a drive that was unplugged once keeps showing
  thousands of errors. After a clean scrub with no new errors since, the app calls them old errors and offers
  to reset them. A scrub that repaired everything is no longer shown as a problem.
- Mounting makes the kernel forget drive names that no longer exist, so a pool whose drives came back under new
  names (for example on a new hub) mounts normally.
- Resetting the error counters also stops kernel messages from before the reset from counting against a
  drive's health. They stay listed under Kernel events.

### Fixed
- Drive names and colors were lost when a pool was forgotten and imported again: the empty local copy
  overwrote the names stored on the pool. Syncing now keeps everything the pool file knows, and a drive
  without a name gets back the one it last had (recognised by its serial number, if no other drive in the
  pool has the same one).

## 1.1.1 — 2026-12-17

- The app shows its real version number. 1.1.0 still called itself 1.0.1; it is otherwise the same.

## 1.1.0 — 2026-12-17

### Safety
- The helper refuses a drive that was replugged or swapped after you picked it, so a moved `/dev/sdX` name can
  no longer lead to erasing the wrong drive (needs Linux 5.15 or newer).
- Eject never detaches a drive that is still in use, and refuses while another partition of it is mounted.
  It now reports drives that could not be powered off.
- Destroy erases only the pool's own partitions, not everything else on the same drives.
- Drives holding LUKS, LVM or ZFS are never erased, even when locked or inactive, and neither is any drive
  another program has in use. Quoted `UUID="…"` entries in `/etc/fstab` are recognised.

### Added
- After destroying a pool, the app offers to power off its drives.

### Fixed
- Destroy finishes cleaning up even if `/etc/fstab` cannot be changed, and tells you which line to delete.
  Before, the erased pool stayed in the list.
- Kernel events are no longer blamed on the wrong drive. Names like `sdc`, USB ports and `md127` are reused, so a
  new drive inherited the errors of the one before it. A drive that was replugged keeps its own history.
- The kernel events tab really covers 7 days. Before, it only went back to the last boot. A drive's health still
  depends only on events since the last boot.
- Diagnostics also hide the serial number a USB bridge reports in the kernel log.
- Resets of USB 3 drives (`reset SuperSpeed USB device`) count as warnings, like those of USB 2 drives.
- The kernel events tab lists the newest events first, and diagnostics contain the newest instead of the oldest.
- Pools mounted at a path with a space, or in several places, are recognised and unmounted completely.
- "Mount at boot" could not be changed while another pool was unplugged, or before the pool's folder existed.

## 1.0.1 — 2026-12-07

- Removed the upgrade path from the unreleased "usbpool-gui" prototype (old settings, config and pool-file
  formats). Nothing changes for 1.0.0 installations.
- If the settings file is in a format the app does not recognise, it is now kept as
  `config.json.unreadable` instead of being overwritten.

## 1.0.0 — 2026-12-07

First public release.

Combine USB sticks, external SSDs and external hard drives into one redundant drive on Linux, and keep an eye
on its health.

### Highlights
- **Two pool types:** btrfs (single, RAID0, RAID1, RAID1C3, RAID1C4, RAID10; RAID5/6 marked experimental)
  and mdadm (RAID1/5/6/10 with ext4 or xfs).
- **Any USB drive:** sticks, SSDs and hard drives. Internal disks are never offered, and you can protect
  drives (e.g. a backup disk) so they are never shown.
- **Create wizard:** diagrams of how data and parity are spread, capacity estimates, and a separate erase
  confirmation for every drive that holds data.
- **Health at a glance:** error counters, scrub/check results, kernel events, and hints such as "USB 3 drive
  running at USB 2 speed" or "drives share one USB 2.0 bus".
- **Explanations everywhere:** ⓘ buttons and tooltips on every term, plus a glossary.
- **Maintenance:** add or replace drives, rebalance or reshape, mount at boot, show the pool as one drive in
  file managers, and eject safely.

> Redundancy is not a backup. Keep backups of anything important.
