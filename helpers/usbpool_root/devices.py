# SPDX-License-Identifier: GPL-3.0-or-later
"""Block-device facts and the safety rules for drives usbpool may erase."""
import json
import os
import re

from .common import capture, die, run

LSBLK_COLS = "NAME,PATH,TYPE,TRAN,RM,ROTA,SIZE,MOUNTPOINTS,FSTYPE,UUID,PARTUUID,LABEL,PARTLABEL,SERIAL,MODEL"


def walk(node):
    yield node
    for c in node.get("children") or []:
        yield from walk(c)


def lsblk(path=None):
    args = ["lsblk", "-J", "-b", "-o", LSBLK_COLS] + ([path] if path else [])
    rc, out, _ = capture(*args)
    if rc != 0:
        return []
    try:
        return json.loads(out)["blockdevices"]
    except (ValueError, KeyError):
        return []


def udev_props(path):
    rc, out, _ = capture("udevadm", "info", "-q", "property", "-n", path)
    props = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        props[k] = v
    return props


def disk_of(path):
    """lsblk node (whole disk, with children) that contains the block device `path`."""
    real = os.path.realpath(path)
    rc, out, _ = capture("lsblk", "-n", "-s", "-l", "-o", "PATH,TYPE", real)
    disk = None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] in ("disk", "loop"):
            disk = parts[0]
            break
    target = disk or real
    nodes = lsblk(target)
    return nodes[0] if nodes else None


def drive_class(disk):
    if not disk:
        return "unknown"
    if disk.get("type") == "loop":
        return "loop"
    if disk.get("rm") in (True, 1, "1"):
        return "stick"
    if disk.get("rota") in (True, 1, "1"):
        return "hdd"
    return "ssd"


def drive_key(disk):
    """Stable identifier used for the PROTECTED list: the udev ID_SERIAL (vendor_model_serial)."""
    if not disk:
        return None
    props = udev_props(disk["path"])
    return props.get("ID_SERIAL") or props.get("ID_WWN") or None


def system_disks():
    """Disks that hold any mounted filesystem outside removable-media/pool areas, or active swap."""
    names = set()
    rc, out, _ = capture("findmnt", "-J", "-l", "-o", "SOURCE,TARGET")
    try:
        mounts = json.loads(out)["filesystems"] if rc == 0 else []
    except (ValueError, KeyError):
        mounts = []
    sources = []
    for m in mounts:
        t, src = m.get("target") or "", (m.get("source") or "").split("[")[0]
        if not src.startswith("/dev/"):
            continue
        if t in ("/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home") or t.startswith(("/usr/", "/var/")):
            sources.append(src)
    try:
        with open("/proc/swaps") as f:
            sources += [ln.split()[0] for ln in f.readlines()[1:] if ln.startswith("/dev/")]
    except OSError:
        pass
    for src in sources:
        d = disk_of(src)
        if d:
            names.add(d["name"])
    return names


def fstab_refs():
    """Identifiers mentioned as sources in /etc/fstab (and crypttab), normalised."""
    refs = set()
    for path in ("/etc/fstab", "/etc/crypttab"):
        try:
            with open(path) as f:
                for line in f:
                    fields = line.split()
                    if not fields or fields[0].startswith("#"):
                        continue
                    for spec in fields[:2] if path.endswith("crypttab") else fields[:1]:
                        if "=" in spec:
                            k, _, v = spec.partition("=")
                            refs.add(f"{k.upper()}={v}")
                        elif spec.startswith("/dev/"):
                            refs.add("DEV=" + os.path.realpath(spec))
        except OSError:
            pass
    return refs


def node_refs(n):
    out = {"DEV=" + n["path"]}
    for k, col in (("UUID", "uuid"), ("PARTUUID", "partuuid"), ("LABEL", "label"), ("PARTLABEL", "partlabel")):
        if n.get(col):
            out.add(f"{k}={n[col]}")
    return out


def pool_drive_problem(disk, conf):
    """Why this whole disk can never be part of a usbpool pool, or None."""
    if not disk:
        return "not found"
    if disk.get("type") == "loop":
        return None if conf["ALLOW_LOOP"] == "yes" else "a loop device (only allowed in test setups)"
    if disk.get("type") != "disk":
        return "not a whole disk"
    if disk.get("tran") != "usb":
        return "not a USB drive; usbpool only uses USB-attached drives"
    if disk["name"] in system_disks():
        return "the disk your system runs from"
    return None


def check_candidate(dev, conf, pool_id=None):
    """Return the lsblk node of a USB drive that is safe to erase into a pool, or abort."""
    loop_ok = conf["ALLOW_LOOP"] == "yes"
    if not (re.fullmatch(r"/dev/sd[a-z]{1,3}", dev) or (loop_ok and re.fullmatch(r"/dev/loop\d+", dev))):
        die(f"{dev}: only whole USB disks (/dev/sdX) are accepted")
    if not os.path.exists(dev):
        die(f"{dev} does not exist")
    disk = disk_of(dev)
    if not disk or disk.get("path") != dev:
        die(f"{dev} is not a whole disk")
    why = pool_drive_problem(disk, conf)
    if why:
        die(f"{dev} is {why}")
    if int(disk.get("size") or 0) < 1 << 30:
        die(f"{dev} is smaller than 1 GiB")
    key = drive_key(disk)
    if key and key in conf["PROTECTED_SET"]:
        die(f"{dev} is on the protected list (never offered); remove it from PROTECTED in /etc/usbpool.conf first")
    refs = fstab_refs()
    for n in walk(disk):
        mounts = [m for m in (n.get("mountpoints") or []) if m]
        if mounts:
            die(f"{n['path']} is mounted at {', '.join(mounts)}; unmount it first")
        if n.get("fstype") in ("swap",) or n.get("type") in ("crypt", "lvm"):
            die(f"{n['path']} is in use ({n.get('fstype') or n.get('type')})")
        if node_refs(n) & refs:
            die(f"{n['path']} is listed in /etc/fstab or /etc/crypttab; remove that entry first")
        holders = f"/sys/class/block/{n['name']}/holders"
        if os.path.isdir(holders) and os.listdir(holders):
            die(f"{n['path']} is in use by another device (RAID/LVM/encryption)")
        if n.get("fstype") == "btrfs" and n.get("uuid"):
            if n["uuid"] == pool_id:
                die(f"{n['path']} is already part of this pool")
            if os.path.isdir(f"/sys/fs/btrfs/{n['uuid']}"):
                die(f"{n['path']} belongs to a mounted btrfs filesystem")
            rc, out, _ = capture("btrfs", "filesystem", "show", "--raw", n["uuid"])
            m = re.search(r"Total devices (\d+)", out)
            if m and int(m.group(1)) > 1:
                die(f"{n['path']} is a drive of another btrfs pool; destroy that pool first")
        if n.get("fstype") == "linux_raid_member":
            if n.get("uuid") == pool_id:
                die(f"{n['path']} is already part of this pool")
            die(f"{n['path']} is a drive of an mdadm array; destroy that pool first")
    return disk


def wipe(disk):
    """Remove every signature (filesystems, RAID superblocks, partition tables) from a drive."""
    for n in reversed(list(walk(disk))):
        if n.get("fstype") == "linux_raid_member":
            run("mdadm", "--zero-superblock", "--force", n["path"], check=False)
        run("wipefs", "-a", "-f", n["path"])
    if disk.get("type") == "disk":
        run("blockdev", "--rereadpt", disk["path"], check=False)
    run("udevadm", "settle")


def power_off(disk_path):
    """Spin down / power off a USB drive so it is safe to unplug."""
    if capture("which", "udisksctl")[0] == 0:
        if run("udisksctl", "power-off", "--no-user-interaction", "-b", disk_path, check=False) == 0:
            return True
    name = os.path.basename(disk_path)
    try:
        with open(f"/sys/block/{name}/device/delete", "w") as f:
            f.write("1\n")
        print(f"Detached {disk_path} from the system.", flush=True)
        return True
    except OSError as e:
        print(f"Could not power off {disk_path}: {e}", flush=True)
        return False
