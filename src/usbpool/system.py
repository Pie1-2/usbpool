# SPDX-License-Identifier: GPL-3.0-or-later
"""Unprivileged readers: lsblk, udev, sysfs, findmnt, fstab, kernel journal, tool availability."""
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import uuid

from .config import SYS_CONF

LSBLK_COLS = "NAME,PATH,TYPE,TRAN,RM,ROTA,SIZE,MODEL,VENDOR,SERIAL,FSTYPE,UUID,PARTUUID,LABEL,PARTLABEL,MOUNTPOINTS"


def human(n):
    if n is None:
        return "–"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(n) < 1024 or unit == "PiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def run(args, timeout=10):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "LC_ALL": "C"})
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def boot_time():
    """When this boot started, in seconds since the epoch."""
    for line in (read("/proc/stat", "") or "").splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    return 0


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def walk(node):
    yield node
    for c in node.get("children") or []:
        yield from walk(c)


def have(tool):
    return shutil.which(tool) is not None or os.path.exists(f"/usr/sbin/{tool}") or os.path.exists(f"/sbin/{tool}")


# ----------------------------------------------------------------------------- settings

def load_sys_conf():
    conf = {"PROTECTED": ""}
    for line in (read(SYS_CONF, "") or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            conf[k.strip()] = v.strip()
    conf["PROTECTED_SET"] = set(conf["PROTECTED"].split())
    return conf


# Options every pool is mounted with, unless the settings file turns them off (mirrors the root helper).
SAFE_OPTS = {"nosuid": "suid", "nodev": "dev"}


def missing_safe_opts(opts, pool_type):
    """The SAFE_OPTS a mount or an fstab line (list of options) lacks. Pools set up before 1.2.1 have none."""
    allowed = load_sys_conf().get("MOUNT_OPTS_BTRFS" if pool_type == "btrfs" else "MOUNT_OPTS", "").split(",")
    return [o for o, off in SAFE_OPTS.items() if o not in opts and off not in opts and off not in allowed]


# ----------------------------------------------------------------------------- block devices

def lsblk_all():
    rc, out, _ = run(["lsblk", "-J", "-b", "-o", LSBLK_COLS])
    try:
        return json.loads(out)["blockdevices"] if rc == 0 else []
    except ValueError:
        return []


_udev_cache = {}


def disk_seqs():
    """{disk name: kernel sequence number}; a replugged or swapped drive gets a new number."""
    try:
        names = os.listdir("/sys/block")
    except OSError:
        return {}
    seqs = {n: read(f"/sys/block/{n}/diskseq") for n in names}
    return {n: s for n, s in seqs.items() if s}


def udev_props(path, max_age=30):
    now = time.monotonic()
    hit = _udev_cache.get(path)
    if hit and now - hit[0] < max_age:
        return hit[1]
    rc, out, _ = run(["udevadm", "info", "-q", "property", "-n", path])
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line) if rc == 0 else {}
    _udev_cache[path] = (now, props)
    return props


def forget_udev_cache():
    _udev_cache.clear()


def drive_class(d):
    if not d:
        return "unknown"
    if d.get("type") == "loop":
        return "loop"
    if d.get("rm") in (True, 1, "1"):
        return "stick"
    if d.get("rota") in (True, 1, "1"):
        return "hdd"
    return "ssd"


CLASS_TEXT = {"stick": "USB stick", "ssd": "USB SSD", "hdd": "USB hard drive", "loop": "Loop device (test)",
              "unknown": "Drive"}
CLASS_ICON = {"stick": "drive-removable-media-usb", "ssd": "drive-harddisk-solidstate",
              "hdd": "drive-harddisk", "loop": "drive-harddisk", "unknown": "drive-harddisk"}


def disk_title(d):
    vendor, model = (d.get("vendor") or "").strip(), (d.get("model") or "").strip()
    if vendor and model.upper().startswith(vendor.upper()):
        vendor = ""
    return " ".join(x for x in (vendor, model) if x) or d.get("name", "?")


def contents_text(d):
    parts = []
    for n in walk(d):
        if n.get("fstype"):
            label = f" “{n['label']}”" if n.get("label") else ""
            parts.append(f"{n['fstype']}{label}")
    if not parts and d.get("children"):
        parts.append(f"{len(d['children'])} partition(s)")
    return ", ".join(parts) if parts else "empty (no filesystem found)"


# Contents the root helper refuses to erase, even when not in use right now.
KEEP_FSTYPES = {"swap": "swap space", "crypto_LUKS": "a LUKS-encrypted volume", "LVM2_member": "an LVM volume",
                "zfs_member": "part of a ZFS pool"}


def kept_content(d):
    return next((KEEP_FSTYPES[n["fstype"]] for n in walk(d) if n.get("fstype") in KEEP_FSTYPES), None)


def has_content(d):
    return any(n.get("fstype") for n in walk(d)) or bool(d.get("children"))


def drive_key(d):
    """Key used for the protected list: udev ID_SERIAL (vendor_model_serial)."""
    props = udev_props(d["path"])
    return props.get("ID_SERIAL") or props.get("ID_WWN")


def system_disk_names(blk):
    """Disks that carry the running system (root, boot, swap...)."""
    names = set()
    sys_targets = ("/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home")
    swaps = {ln.split()[0] for ln in (read("/proc/swaps", "") or "").splitlines()[1:] if ln.startswith("/dev/")}
    for d in blk:
        for n in walk(d):
            mps = [m for m in (n.get("mountpoints") or []) if m]
            if any(m in sys_targets or m.startswith(("/usr/", "/var/")) or m == "[SWAP]" for m in mps) \
                    or n.get("path") in swaps:
                names.add(d["name"])
    return names


def normal_spec(spec):
    """An fstab source as TAG=value, without the quotes and escapes fstab allows (mirrors the root helper)."""
    spec = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), spec)
    k, sep, v = spec.partition("=")
    if not sep or spec.startswith("/"):
        return spec
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return f"{k.upper()}={v}"


def fstab_specs():
    specs = set()
    for path in ("/etc/fstab", "/etc/crypttab"):
        for line in (read(path, "") or "").splitlines():
            fields = line.split()
            if not fields or fields[0].startswith("#"):
                continue
            for spec in (fields[:2] if path.endswith("crypttab") else fields[:1]):
                spec = normal_spec(spec)
                specs.add("DEV=" + os.path.realpath(spec) if spec.startswith("/dev/") else spec)
    return specs


def node_specs(n):
    out = {"DEV=" + n["path"]}
    for k, col in (("UUID", "uuid"), ("PARTUUID", "partuuid"), ("LABEL", "label"), ("PARTLABEL", "partlabel")):
        if n.get(col):
            out.add(f"{k}={n[col]}")
    return out


def fstab_has(fs_uuid):
    if not fs_uuid:
        return None
    for line in (read("/etc/fstab", "") or "").splitlines():
        f = line.split()
        if f and normal_spec(f[0]) == f"UUID={fs_uuid}":
            return f[1] if len(f) > 1 else "?"
    return None


def fstab_opts(fs_uuid):
    """Mount options in the pool's fstab line, or None without one."""
    for line in (read("/etc/fstab", "") or "").splitlines():
        f = line.split()
        if fs_uuid and len(f) > 3 and normal_spec(f[0]) == f"UUID={fs_uuid}":
            return f[3].split(",")
    return None


UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BTRFS_IOC_FS_INFO = 0x8400941f      # _IOR(0x94, 31, struct btrfs_ioctl_fs_info_args): 1024 bytes, fsid at 16


def btrfs_fsid(path):
    """The id of the btrfs filesystem mounted at path, asked from the filesystem itself (no root needed)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        buf = bytearray(1024)
        fcntl.ioctl(fd, BTRFS_IOC_FS_INFO, buf)
        return str(uuid.UUID(bytes=bytes(buf[16:32])))
    except OSError:
        return None
    finally:
        os.close(fd)


def mounted_btrfs_ids():
    """Every mounted btrfs filesystem has a folder in /sys/fs/btrfs."""
    try:
        return {d for d in os.listdir("/sys/fs/btrfs") if UUID_RE.fullmatch(d)}
    except OSError:
        return set()


def mount_table():
    """[(target, filesystem UUID or None)] for every mount, in mount order.

    When all drives of a btrfs pool were unplugged while it was mounted, findmnt no longer knows its UUID
    (the source shows as "<missing disk>"). Ask the filesystem, or failing that, if only one mounted btrfs is
    unaccounted for, it is that one. Same logic as the root helper's mounts.mount_table.
    """
    rc, out, _ = run(["findmnt", "-J", "-l", "-o", "TARGET,UUID,FSTYPE"])      # JSON: paths may contain spaces
    try:
        rows = [[m["target"], m.get("uuid"), m.get("fstype")] for m in json.loads(out)["filesystems"]]
    except (ValueError, KeyError, TypeError):
        return []
    unknown = [r for r in rows if not r[1] and r[2] == "btrfs"]
    for r in unknown:
        r[1] = btrfs_fsid(r[0])
    if any(not r[1] for r in unknown):
        unclaimed = mounted_btrfs_ids() - {r[1] for r in rows if r[1]}
        if len(unclaimed) == 1:
            for r in unknown:
                r[1] = r[1] or next(iter(unclaimed))
    return [(r[0], r[1]) for r in rows]


def mounted_target(fs_uuid):
    if not fs_uuid:
        return None
    return next((t for t, u in mount_table() if u == fs_uuid), None)


def mount_source(mnt):
    if not mnt:
        return None
    rc, out, _ = run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", mnt])
    return os.path.realpath(out.strip().split("[")[0]) if rc == 0 and out.strip() else None


def detect_pools(blk):
    """Pools visible without root: btrfs filesystems and mdadm arrays that sit only on USB disks.

    Returns {pool_id: {"type", "label", "disks": [...], "md": {...} or None}}.
    """
    found = {}
    for d in blk:
        if d.get("type") not in ("disk", "loop"):
            continue
        for n in walk(d):
            fstype, uuid = n.get("fstype"), n.get("uuid")
            if fstype == "btrfs" and uuid:
                e = found.setdefault(uuid, {"type": "btrfs", "label": n.get("label") or "", "disks": [],
                                            "usb": True, "md": None})
            elif fstype == "linux_raid_member" and uuid:
                label = (n.get("label") or "").split(":")[-1]
                e = found.setdefault(uuid, {"type": "mdadm", "label": label, "disks": [], "usb": True, "md": None})
                for c in n.get("children") or []:
                    if (c.get("type") or "").startswith("raid"):
                        e["md"] = {"name": c["name"], "path": c["path"], "level": c["type"],
                                   "fs_uuid": c.get("uuid"), "fstype": c.get("fstype"),
                                   "mountpoints": [m for m in (c.get("mountpoints") or []) if m]}
            else:
                continue
            if d not in e["disks"]:
                e["disks"].append(d)
            e["usb"] &= d.get("tran") == "usb" or d.get("type") == "loop"
    return {u: e for u, e in found.items() if e["usb"]}


# ----------------------------------------------------------------------------- USB topology

USB_SPEED_TEXT = {"1.5": "USB 1.0 low speed", "12": "USB 1.1", "480": "USB 2.0", "5000": "USB 3.0 (5 Gb/s)",
                  "10000": "USB 3.1/3.2 (10 Gb/s)", "20000": "USB 3.2 2×2 (20 Gb/s)", "40000": "USB4 (40 Gb/s)"}


def usb_info(dev):
    """USB facts for a block device like 'sdd': bus, port path, link speed, USB version, driver, hub."""
    p = os.path.realpath(f"/sys/class/block/{dev}/device")
    driver = None
    while p != "/" and not os.path.exists(os.path.join(p, "speed")):
        drv = os.path.join(p, "driver")
        if driver is None and re.search(r":\d+\.\d+$", p) and os.path.islink(drv):
            driver = os.path.basename(os.readlink(drv))
        p = os.path.dirname(p)
    if p == "/":
        return {}
    devpath = read(f"{p}/devpath") or ""
    return {"bus": read(f"{p}/busnum"), "port": devpath, "speed": read(f"{p}/speed"),
            "version": (read(f"{p}/version") or "").strip(), "driver": driver,
            "hub": f"{read(f'{p}/busnum')}-{devpath.rsplit('.', 1)[0]}" if "." in devpath else None,
            "product": read(f"{p}/product"), "manufacturer": read(f"{p}/manufacturer")}


# ----------------------------------------------------------------------------- btrfs / md sysfs

PROFILES = {"single", "dup", "raid0", "raid1", "raid1c3", "raid1c4", "raid10", "raid5", "raid6"}


def btrfs_local(fs_uuid):
    base = f"/sys/fs/btrfs/{fs_uuid}"
    st = {"open": os.path.isdir(base), "devinfo": {}, "exclusive_op": "none", "profiles": {},
          "data_used": None, "usage": {}}
    if not st["open"]:
        return st
    try:
        ids = [d for d in os.listdir(f"{base}/devinfo") if d.isdigit()]
    except OSError:
        ids = []
    for d in ids:
        errs = {}
        for line in (read(f"{base}/devinfo/{d}/error_stats", "") or "").splitlines():
            k, _, v = line.partition(" ")
            if v.strip().isdigit():
                errs[k] = int(v)
        st["devinfo"][int(d)] = {"errors": errs, "missing": read(f"{base}/devinfo/{d}/missing") == "1"}
    st["exclusive_op"] = read(f"{base}/exclusive_operation", "none") or "none"
    for kind in ("data", "metadata", "system"):
        try:
            st["profiles"][kind] = sorted(x for x in os.listdir(f"{base}/allocation/{kind}") if x in PROFILES)
        except OSError:
            st["profiles"][kind] = []
    used = read(f"{base}/allocation/data/bytes_used")
    st["data_used"] = int(used) if used and used.isdigit() else None
    return st


def btrfs_missing(fs_uuid, devinfo):
    """(missing, expected) drives of a mounted btrfs pool.

    Does not rely on the kernel marking an unplugged drive as missing: the pool's drives that no longer exist
    are counted as well. Slot 0 is the target of a running replacement.
    """
    slots = [d for slot, d in devinfo.items() if slot != 0]
    try:
        held = os.listdir(f"/sys/fs/btrfs/{fs_uuid}/devices")
    except OSError:
        held = None
    flagged = sum(d["missing"] for d in slots)
    there = len(slots) if held is None else sum(os.path.exists(f"/sys/class/block/{n}") for n in held)
    return max(flagged, len(slots) - there), len(slots)


def btrfs_usage(mnt):
    usage = {}
    rc, out, _ = run(["btrfs", "filesystem", "usage", "-b", mnt])
    for line in out.splitlines():
        m = re.match(r"\s*([A-Za-z][\w ()/]*?):\s+(-?\d+)\s*(?:\(|$)", line)
        if m:
            usage[m.group(1).strip()] = int(m.group(2))
    return usage


def md_local(md_name):
    base = f"/sys/block/{md_name}/md"
    if not md_name or not os.path.isdir(base):
        return {"open": False}

    def rd(p):
        return read(f"{base}/{p}")
    members = {}
    for d in os.listdir(base):
        if d.startswith("dev-"):
            blk = os.path.basename(os.path.realpath(f"{base}/{d}/block")) if os.path.exists(f"{base}/{d}/block") else d[4:]
            members[blk] = {"state": rd(f"{d}/state") or "", "errors": int(rd(f"{d}/errors") or 0),
                            "slot": rd(f"{d}/slot")}
    size = read(f"/sys/block/{md_name}/size")
    return {"open": True, "level": rd("level"), "raid_disks": int(rd("raid_disks") or 0),
            "degraded": int(rd("degraded") or 0), "array_state": rd("array_state"),
            "sync_action": rd("sync_action"), "sync_completed": rd("sync_completed"),
            "mismatch_cnt": rd("mismatch_cnt"), "last_sync_action": rd("last_sync_action"),
            "size": int(size) * 512 if size and size.isdigit() else None, "members": members}


def statvfs_usage(mnt):
    try:
        s = os.statvfs(mnt)
    except OSError:
        return None
    total = s.f_blocks * s.f_frsize
    return {"total": total, "free": s.f_bavail * s.f_frsize, "used": total - s.f_bfree * s.f_frsize}


# ----------------------------------------------------------------------------- kernel log

EV_ERR = re.compile(r"I/O error|Medium Error|csum failed|checksum error|corrupt(ion)? (detected|found)|"
                    r"unrecoverable|uncorrectable|BTRFS (error|critical)|md/raid.*(Disk failure|not operational)|"
                    r"errs: .*\b(wr|rd|flush|corrupt|gen) [1-9]|over-current|device descriptor read.*error", re.I)
EV_WARN = re.compile(r"reset \S+?[- ]?speed|timed? ?out|offline|BTRFS warning|fail|not ready|rejecting I/O|"
                     r"with status: -?[1-9]|uas_eh_|uas: .*abort|cannot enable|unable to enumerate", re.I)
JOURNAL_GREP = r"(BTRFS|md/raid|md[0-9]+|usb [0-9]+-[0-9.]+:|sd[a-z]+|uas|scsi host[0-9]+:)"


class DriveHistory:
    """Follows which drive was behind a name (sdc), USB port (4-3) or array (md127) while reading the log.

    The kernel reuses all of these, so an old message about "sdc" may be about a drive that is long gone.
    Feed the messages to see() in the order they were logged; afterwards current_name() and friends
    translate what a message referred to into today's names, or None if that drive is not there any more.
    A drive that was unplugged and came back is recognised by its USB ids and serial number.
    """

    def __init__(self):
        self.ambiguous = set()      # ids that two drives had at the same time: cheap sticks share serials
        self.reboot()

    def reboot(self):
        """Every name, port and array is handed out anew."""
        self.ports, self.hosts, self.names, self.arrays = {}, {}, {}, {}
        self.last_usb = None

    @staticmethod
    def _connection():
        return {"open": True, "ids": None, "serial": None, "hosted": False}

    def port(self, port):
        return self.ports.setdefault(port, self._connection())

    def name(self, name):
        return self.names.setdefault(name, {"conn": self._connection(), "lun": None})

    def array(self, name):
        return self.arrays.setdefault(name, object())

    def see(self, msg):
        m = re.match(r"usb (\d+-[\d.]+): (.*)", msg)
        if m:
            self._usb(m.group(1), m.group(2))
            return
        m = re.match(r"scsi host(\d+): (?:usb-storage (\d+-[\d.]+):|(uas)\b)?", msg)
        if m:
            conn = self.port(m.group(2)) if m.group(2) else None
            if m.group(3) and self.last_usb and self.last_usb["open"] and not self.last_usb["hosted"]:
                conn = self.last_usb            # uas does not log its port, but follows the drive's usb lines
            conn = conn or self._connection()
            conn["hosted"] = True
            self.hosts[m.group(1)] = conn
            return
        m = re.match(r"sd (\d+):(\d+:\d+:\d+): \[(sd[a-z]+)\]", msg)
        if m:
            host, lun, name = m.groups()
            cur = self.names.get(name)
            if host not in self.hosts:          # attached before the log starts
                self.hosts[host] = cur["conn"] if cur and cur["lun"] is None else self._connection()
            if cur and cur["conn"] is self.hosts[host] and cur["lun"] in (None, lun):
                cur["lun"] = lun
            else:
                self.names[name] = {"conn": self.hosts[host], "lun": lun}

    def _usb(self, port, text):
        conn = self.ports.get(port)
        if re.match(r"new .*USB device number", text):
            if not conn or conn["ids"] or not conn["open"]:         # else: another try at the same drive
                conn = self.ports[port] = self._connection()
        elif text.startswith("New USB device found"):
            if not conn or conn["ids"] or not conn["open"]:
                conn = self.ports[port] = self._connection()
            conn["ids"] = re.sub(r", bcdDevice.*", "", text)
        elif text.startswith("SerialNumber: "):
            conn = self.port(port)
            conn["serial"] = text[len("SerialNumber: "):].strip()
            ident = self._ident(conn)
            if any(c is not conn and c["open"] and self._ident(c) == ident for c in self.ports.values()):
                self.ambiguous.add(ident)
        elif text.startswith(("USB disconnect", "unable to enumerate")):
            self.port(port)["open"] = False
        self.last_usb = self.port(port)

    @staticmethod
    def _ident(conn):
        return (conn["ids"], conn["serial"]) if conn["ids"] and conn["serial"] else None

    def _same_drive(self, old, new):
        ident = self._ident(old)
        return new["open"] and ident is not None and ident == self._ident(new) and ident not in self.ambiguous

    def current_name(self, name, then):
        same = self.names.get(name) is then
        if same and then["conn"]["open"]:
            return name
        return next((n for n, now in self.names.items()
                     if now["lun"] == then["lun"] and self._same_drive(then["conn"], now["conn"])),
                    name if same else None)

    def current_port(self, port, then):
        same = self.ports.get(port) is then
        if same and then["open"]:
            return port
        return next((p for p, now in self.ports.items() if self._same_drive(then, now)), port if same else None)

    def current_array(self, name, then):
        return name if self.arrays.get(name) is then else None


def parse_journal(text):
    """Events from the output of JOURNAL_ARGS (newest first), oldest first."""
    return parse_events("\n".join(reversed(text.splitlines())))


def parse_events(text):
    """Events from kernel log lines in the order they were logged. Their devs, ports and fsdev are today's
    names of the drives concerned; names that meanwhile belong to another drive are left out.
    "earlier" is set on events from before the last reboot."""
    events, seen, hist, boot = [], [], DriveHistory(), 0
    for line in text.splitlines():
        if line.startswith("-- Boot "):
            hist.reboot()
            boot += 1
            continue
        ts, _, rest = line.partition(" ")
        _, sep, msg = rest.partition("kernel: ")
        if not sep or "UFW" in msg or "audit:" in msg:
            continue
        if "BTRFS" in msg:
            devs = set(re.findall(r"bdev /dev/(sd[a-z]{1,3})", msg))
            fsdev = set(re.findall(r"\(device (sd[a-z]{1,3})\)", msg))
        else:
            devs = set(re.findall(r"\b(sd[a-z]{1,3})\d*\b", msg))
            fsdev = set(re.findall(r"\b(md\d+)\b", msg))
        ports = set(re.findall(r"usb (\d+-[\d.]+):", msg))
        msg = msg.strip()
        hist.see(msg)
        seen.append(({n: hist.name(n) for n in devs}, {p: hist.port(p) for p in ports},
                     {n: hist.array(n) if n.startswith("md") else hist.name(n) for n in fsdev}))
        stopped = re.match(r"md: (md\d+) stopped", msg)
        if stopped:
            hist.arrays[stopped.group(1)] = object()        # the next array may get the same number
        sev = "bad" if EV_ERR.search(msg) else "warn" if EV_WARN.search(msg) else "ok"
        events.append({"ts": ts, "msg": msg, "sev": sev, "boot": boot})
    for e, (devs, ports, fsdev) in zip(events, seen, strict=True):
        e["earlier"] = e.pop("boot") != boot
        e["devs"] = {hist.current_name(n, then) for n, then in devs.items()} - {None}
        e["ports"] = {hist.current_port(p, then) for p, then in ports.items()} - {None}
        e["fsdev"] = {hist.current_array(n, then) if n.startswith("md") else hist.current_name(n, then)
                      for n, then in fsdev.items()} - {None}
    return events


# _TRANSPORT=kernel instead of -k, which only covers the current boot.
JOURNAL_ARGS = ["journalctl", "_TRANSPORT=kernel", "--since=-7d", "-o", "short-iso", "--no-pager", "-n", "5000", "--reverse",
                "-g", JOURNAL_GREP]     # -n with -g implies --reverse anyway


# ----------------------------------------------------------------------------- distro hints

PACKAGES = {
    # tool: {package manager: package}
    "mkfs.btrfs": {"pacman": "btrfs-progs", "apt": "btrfs-progs", "dnf": "btrfs-progs", "zypper": "btrfsprogs"},
    "mdadm": {"pacman": "mdadm", "apt": "mdadm", "dnf": "mdadm", "zypper": "mdadm"},
    "mkfs.ext4": {"pacman": "e2fsprogs", "apt": "e2fsprogs", "dnf": "e2fsprogs", "zypper": "e2fsprogs"},
    "mkfs.xfs": {"pacman": "xfsprogs", "apt": "xfsprogs", "dnf": "xfsprogs", "zypper": "xfsprogs"},
    "udisksctl": {"pacman": "udisks2", "apt": "udisks2", "dnf": "udisks2", "zypper": "udisks2"},
    "lsusb": {"pacman": "usbutils", "apt": "usbutils", "dnf": "usbutils", "zypper": "usbutils"},
}
INSTALL_CMD = {"pacman": "sudo pacman -S", "apt": "sudo apt install", "dnf": "sudo dnf install",
               "zypper": "sudo zypper install"}


def package_manager():
    for pm in ("pacman", "apt", "dnf", "zypper"):
        if shutil.which(pm):
            return pm
    return None


def install_hint(tool):
    pm = package_manager()
    pkg = PACKAGES.get(tool, {}).get(pm) if pm else None
    if pm and pkg:
        return f"{INSTALL_CMD[pm]} {pkg}"
    return f"install the package that provides “{tool}”"
