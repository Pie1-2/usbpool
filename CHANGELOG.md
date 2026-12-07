# Changelog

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
