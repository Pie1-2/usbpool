# USB Pool

![CI](https://github.com/Pie1-2/usbpool/actions/workflows/ci.yml/badge.svg)

Combine USB sticks, external SSDs and external hard drives into **one redundant drive**, and keep an eye on
its health. This is a Linux desktop app (Qt) on top of **btrfs** or **mdadm**, the storage tools already in
the kernel.

![The main window: a healthy three-stick btrfs RAID1 pool, with the map of which drives share copies](docs/screenshots/main-window.png)

- **Plug and click:** a wizard to create a pool, automatic detection of existing pools, and one-click import
  of a pool made on another computer.
- **Your choice of redundancy:**
  - btrfs: 2, 3 or 4 copies, RAID10, or no redundancy. RAID5/6 is offered as experimental.
  - mdadm: RAID1, RAID5, RAID6 or RAID10, with ext4 or xfs on top.
- **See where your data lives:** a map of which drives share copies, or how parity rotates across them.
  There are no "parity drives".
- **Health at a glance:**
  - per-drive error counters and scrub/check results
  - kernel events such as USB resets and I/O errors
  - degraded-mode warnings
- **Hardware hints:** for example "USB 3 drive running at USB 2 speed", "two drives share one USB 2.0 bus"
  and "all drives are behind one hub".
- **Maintenance:** add or replace drives, rebalance or reshape, scrub or check, mount at boot (`nofail`, so
  boot never hangs), show the pool as one drive in Dolphin/Nautilus, and eject safely.
- **Explanations everywhere:** every term has an ⓘ button and a tooltip, and *Help → Glossary* has them
  all.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/create-type.png" alt="Create wizard, step 1: pool type and redundancy, with a diagram of how the copies are spread"></td>
    <td width="50%"><img src="docs/screenshots/create-drives.png" alt="Create wizard, step 2: choosing drives; drives already in a pool cannot be picked, and drives holding data are flagged"></td>
  </tr>
  <tr>
    <td align="center"><sub>Creating a pool: choose the redundancy…</sub></td>
    <td align="center"><sub>…then the drives. Drives in use can't be picked, and data is flagged in red.</sub></td>
  </tr>
</table>

> **Redundancy is not a backup.** A pool survives a failing drive, not deleting the wrong folder, a
> power surge that kills every drive at once, or theft. Keep backups of anything important.

## Requirements

- Linux with systemd, udev and polkit (`pkexec`)
- Python 3.10+ and PySide6 (Qt 6). install.sh offers a private virtualenv if your distro has no package.
- `btrfs-progs` for btrfs pools and/or `mdadm` plus `e2fsprogs`/`xfsprogs` for mdadm pools
- Optional: `udisks2` (Eject), `usbutils` (diagnostics)

| Distro        | Command |
|---------------|---------|
| Arch, CachyOS | `sudo pacman -S pyside6 btrfs-progs mdadm e2fsprogs xfsprogs udisks2 usbutils` |
| Debian 13, Ubuntu 24.04+ | `sudo apt install python3-pyside6.qtwidgets pkexec btrfs-progs mdadm e2fsprogs xfsprogs udisks2 usbutils` |
| Fedora        | `sudo dnf install python3-pyside6 btrfs-progs mdadm e2fsprogs xfsprogs udisks2 usbutils` |
| openSUSE      | `sudo zypper install python3-PySide6 btrfsprogs mdadm e2fsprogs xfsprogs udisks2 usbutils` |

## Install

```sh
git clone https://github.com/Pie1-2/usbpool.git
cd usbpool
sudo ./install.sh            # add --venv to get PySide6 from PyPI into /opt/usbpool/venv
```

Then start **USB Pool** from the app menu, or run `usbpool`.

Updating works the same way: pull, then run `sudo ./install.sh` again. Your pools and settings are kept.

## Which pool type?

|                         | **btrfs** (recommended) | **mdadm** |
|-------------------------|-------------------------|-----------|
| Detects silent corruption | ✔ every block has a checksum, and bad copies are repaired from good ones | ✘ a check finds copies that differ, but not which one is right |
| Mixed drive sizes       | ✔ uses (almost) all space | uses the smallest drive's size on every drive |
| Parity (RAID5/6)        | experimental, not for important data | ✔ mature |
| Add a drive             | instant, optional rebalance | reshape (hours on USB) |
| Readable on             | Linux | Linux |

Cheap USB sticks are known to return wrong data without reporting an error. That makes btrfs with two or
three copies the safest choice for them.

## How it keeps you safe

usbpool can erase drives, so it is careful about which ones:

- Only **USB** drives are offered. Internal disks never appear, and neither does any disk holding the running
  system.
- The root helper checks every drive again before erasing it, independently of the GUI. It refuses drives
  that:
  - are mounted
  - hold swap, LVM, LUKS or ZFS, even when not in use at the moment
  - are in use by anything else
  - are listed in `/etc/fstab` or `/etc/crypttab`
  - belong to another pool
  - are no longer the drive you picked, because drives were plugged in or out since
- **Destroy** erases only the pool itself. Other partitions on the same drives are kept.
- **Eject** refuses while anything else on those drives is mounted, and never detaches a drive that is in use.
- Drives with data on them need their own **"Yes, erase it"** tick. Large external drives with data get a
  red "backup drive?" warning, and the summary asks you to type the pool name.
- Right-click a drive and choose **Never offer this drive** to protect it permanently, for example your
  backup disk. This is stored as `PROTECTED=` in `/etc/usbpool.conf`.
- Every `/etc/fstab` change is backed up first, checked with `findmnt --verify`, and rolled back if the change
  caused an error. The very first backup and the four newest are kept.
- Pools are mounted with `nosuid,nodev`, like other USB drives: a program on a pool that someone else made cannot
  get root rights. For a pool set up with usbpool 1.2.0 or older, the app offers to turn this on.

**Privileges:**
- The GUI runs as your user. Two small root-owned helpers do the privileged work through polkit.
- Reading status needs no password.
- Every change asks for the admin password, which polkit remembers for a few minutes.

## Moving a pool to another computer

1. Install usbpool there.
2. Plug in the drives.
3. Choose **Import pool…**.

Drive names and colors are stored on the pool itself, in `.usbpool.json`, so they come along.

## Hardware notes

USB storage is much more varied than internal disks. Things that help:

- **Power:** spinning hard drives and several SSDs on one hub need a *powered* hub. Most "random"
  disconnects are power or cable problems.
- **Spread the drives:** two USB 2.0 drives on the same bus share about 40 MB/s. Drives behind one hub all
  disappear together if the hub resets. The app tells you when either applies.
- **Identical sticks** are fine. usbpool tells drives apart by the member UUID the filesystem gives each one,
  not by serial number, which cheap sticks and USB-SATA bridges often duplicate or omit.
- **A larger replacement** is used only up to the size of the drive it replaced. If the rest is of use to a btrfs
  pool, the app offers **Use full size** once the replacement has finished.
- **Hard drives** get a 30 s start-up timeout in fstab instead of 10 s, so they have time to spin up at boot.

### USB bridge quirks (UAS)

Some USB-to-SATA bridges misbehave with the fast **UAS** driver. The symptoms are `uas_eh_abort_handler`,
`reset SuperSpeed USB device` or `I/O error` lines under *Kernel events*. You can make the kernel use the
older `usb-storage` driver for that one device:

```sh
lsusb                                  # find the bridge, e.g. ID 152d:0578
echo 'options usb-storage quirks=152d:0578:u' | sudo tee /etc/modprobe.d/usbpool-quirks.conf
sudo mkinitcpio -P    # Arch; Debian/Ubuntu: sudo update-initramfs -u; Fedora: sudo dracut -f
```

Replug the drive (or reboot). Its card in usbpool should now show `usb-storage`.

## Troubleshooting

- **"Drives missing" after boot:** the pool mounts only when all its drives are present. Plug the missing
  drive in and press Mount. To reach the data without it, use **Mount degraded**, then **Replace…** the
  missing drive.
- **Error counters are not zero:** run a scrub or check. If the numbers keep growing, look at *Kernel events*.
  USB resets point to the cable, port or power. Media errors point to the drive. The counters keep old errors
  until they are reset: a drive that was unplugged while in use counts every write it missed. After a clean
  scrub, the app offers to reset them.
- **A drive was unplugged while the pool was mounted and is back now:** btrfs cannot take it back while the
  pool stays mounted. Press **Remount** in the message the app shows. It mounts the pool again and starts a
  scrub that copies over what the drive missed.
- **All drives were unplugged while the pool was mounted:** the pool stays mounted with nothing behind it, and
  its drives cannot be used again until it is unmounted. The app shows "Drives unplugged" with **Unmount** (or
  **Remount** once the drives are back). Import also lists such a pool if you had forgotten it.
- **A drive that was replaced turns up again:** it still carries the pool's id, and after a replacement on btrfs
  even the same member UUID as the new drive. Linux can then pick the wrong one: mounting at boot fails ("File
  exists"), or the pool runs with the outdated drive. usbpool itself mounts the right drives, tells you about the
  old one and offers to erase it (select the pool to see this). Otherwise, unplug it.
- **The file manager cannot unmount the pool** ("target is busy"): usually a scrub or rebalance is running, or
  a program has a file or folder open on the pool. Use **Unmount** or **Eject** in usbpool instead. It stops a
  running scrub (after asking) and tells you which programs are still using the pool.
- **Bug reports:** use *Help → Copy diagnostics*. It collects versions, `lsusb -t`, `lsblk`, mdstat and recent
  kernel events, with serial numbers and UUIDs replaced by placeholders. Read it before posting.

## Uninstall

```sh
sudo ./uninstall.sh          # keeps pools, fstab lines and file-manager rules
sudo ./uninstall.sh --purge  # also removes those and the fstab backups (asks first). Data on the drives is never touched.
```

## Development

```sh
python3 -m unittest discover -s tests -t .      # unit tests, no root needed
sudo tests/integration/loop_test.sh             # end-to-end on loop devices (creates and destroys test pools)
PYTHONPATH=src USBPOOL_HELPER_DIR=$PWD/helpers python3 -m usbpool    # run from the source tree
```

The integration test uses a private settings file with `ALLOW_LOOP=yes`, which the helpers only honour when
run directly as root, not through pkexec. It never touches real drives or `/etc/fstab`.

Layout:
- `src/usbpool/`: the unprivileged GUI
- `helpers/`: the root side (`usbpool-status`, `usbpool-admin`, `usbpool_root/`)
- `data/`: the polkit policy, desktop file and icon

## Credits

Written by [Pie1-2](https://github.com/Pie1-2) together with **Claude** (Anthropic's AI assistant).

## License

GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
