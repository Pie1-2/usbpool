# Changelog

## 1.0.0 — 2026-12-07

First public release. This rewrites the single-pool "usbpool-gui" prototype as a general tool.

- **Pool types:** btrfs (single, RAID0, RAID1, RAID1C3, RAID1C4, RAID10, experimental RAID5/6) and mdadm
  (RAID1/5/6/10 with ext4 or xfs).
- **Drives:** any USB drive (sticks, SSDs, hard drives). Internal disks are never offered. Drives can be
  protected by serial.
- **Drive identity:** drives are identified by their filesystem member UUID, which is robust against
  duplicate or missing serial numbers.
- **Create wizard:** layout diagrams, capacity estimates, a per-drive erase confirmation and a typed final
  confirmation.
- **Help:** glossary, ⓘ info buttons and tooltips throughout.
- **USB hints:** link speed, shared buses, hubs and UAS problems. Eject. Anonymized diagnostics.
- **Install:** distro-neutral install.sh/uninstall.sh with an optional PySide6 virtualenv.
- **Upgrading from usbpool-gui:** settings, drive names and `.usbpool.json` are migrated automatically.
