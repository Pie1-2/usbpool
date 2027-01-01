# SPDX-License-Identifier: GPL-3.0-or-later
"""btrfs backend: one filesystem spread over all drives."""
import os
import re

from . import devices, mounts, udev
from .common import Abort, capture, check_label, die, have, run

TYPE = "btrfs"
# profile -> (minimum drives, drive failures survived)
PROFILES = {
    "single": (1, 0), "raid0": (2, 0), "raid1": (2, 1), "raid1c3": (3, 2), "raid1c4": (4, 3),
    "raid10": (4, 1), "raid5": (3, 1), "raid6": (4, 2),
}
METADATA_PROFILES = ("raid1", "raid1c3", "raid1c4", "dup", "single")


# ----------------------------------------------------------------------------- reading

def parse_show(out):
    """Parse `btrfs filesystem show --raw` into pool dicts."""
    pools, cur = [], None
    for line in out.splitlines():
        m = re.match(r"Label:\s+(?:'(.*)'|none)\s+uuid:\s+(\S+)", line.strip())
        if m:
            cur = {"type": TYPE, "label": m.group(1) or "", "id": m.group(2), "fs_uuid": m.group(2),
                   "total_devices": None, "fs_used": None, "some_missing": False, "devices": []}
            pools.append(cur)
            continue
        if cur is None:
            continue
        m = re.search(r"Total devices (\d+) FS bytes used (\d+)", line)
        if m:
            cur["total_devices"], cur["fs_used"] = int(m.group(1)), int(m.group(2))
        m = re.search(r"devid\s+(\d+)\s+size\s+(\d+)\s+used\s+(\d+)\s+path\s+(\S.*)", line)
        if m:
            path = m.group(4).strip()
            missing = "missing" in path.lower()
            cur["devices"].append({"slot": int(m.group(1)), "size": int(m.group(2)), "used": int(m.group(3)),
                                   "path": None if missing else path.split()[0], "missing": missing})
        if "devices missing" in line:
            cur["some_missing"] = True
    for p in pools:
        present = [d for d in p["devices"] if not d["missing"]]
        if p["total_devices"] and len(present) < p["total_devices"]:
            p["some_missing"] = True
        p["some_missing"] |= any(d["missing"] for d in p["devices"])
    return pools


def scan():
    rc, out, _ = capture("btrfs", "filesystem", "show", "--raw")
    pools = parse_show(out)
    for p in pools:
        _annotate(p)
    return pools


def find(pool_id):
    rc, out, _ = capture("btrfs", "filesystem", "show", "--raw", pool_id)
    pool = next((p for p in parse_show(out) if p["id"] == pool_id), None)
    if pool:
        _annotate(pool)
    return pool


def _annotate(pool):
    pool["mounted_at"] = mounts.mounted_target(pool["id"])
    pool["mountpoint"] = mounts.mountpoint_for(pool["id"], pool["label"], pool["id"])
    for d in pool["devices"]:
        if d["path"]:
            d["sub"] = devices.udev_props(d["path"]).get("ID_FS_UUID_SUB")
    pool["level"] = None


def parse_chunk_tree(out):
    chunks, cur, dev_uuids, devid = [], None, {}, None
    for line in out.splitlines():
        m = re.search(r"^\s*devid (\d+) total_bytes", line)
        if m:
            devid = int(m.group(1))
            continue
        m = re.match(r"^\s*uuid ([0-9a-f-]{36})\s*$", line)
        if m and devid is not None:
            dev_uuids[str(devid)] = m.group(1)
            devid = None
            continue
        m = re.search(r"length (\d+) owner \d+ stripe_len \d+ type (\S+)", line)
        if m:
            kind, _, prof = m.group(2).partition("|")
            cur = {"length": int(m.group(1)), "kind": kind.lower(), "profile": (prof or "single").lower(),
                   "devids": []}
            chunks.append(cur)
            continue
        m = re.search(r"stripe \d+ devid (\d+) offset", line)
        if m and cur is not None:
            cur["devids"].append(int(m.group(1)))
    sets, per_dev, profiles = {}, {}, {}
    for c in chunks:
        if c["kind"] not in ("data", "metadata", "system"):
            continue
        key = tuple(sorted(set(c["devids"])))
        s = sets.setdefault(key, {"slots": list(key), "data": 0, "metadata": 0, "system": 0})
        s[c["kind"]] += c["length"]
        profiles.setdefault(c["kind"], set()).add(c["profile"])
        per_stripe = c["length"] if c["profile"] in ("single", "dup") or c["profile"].startswith("raid1") \
            else c["length"] // max(1, len(c["devids"]))
        for d in c["devids"]:
            pd = per_dev.setdefault(str(d), {"data": 0, "metadata": 0, "system": 0})
            pd[c["kind"]] += per_stripe
    return {"sets": sorted(sets.values(), key=lambda s: s["slots"]), "per_dev": per_dev,
            "profiles": {k: sorted(v) for k, v in profiles.items()}, "dev_uuids": dev_uuids}


def chunk_layout(dev_path):
    rc, out, err = capture("btrfs", "inspect-internal", "dump-tree", "-t", "chunk", dev_path)
    if rc != 0:
        return {"error": (err or out).strip()[:300]}
    return parse_chunk_tree(out)


def superblock(path):
    """Which slot of the pool a drive was made for, and the last change of the pool it saw (its generation)."""
    rc, out, _ = capture("btrfs", "inspect-internal", "dump-super", path)
    f = dict(p for p in (line.split(None, 1) for line in out.splitlines()) if len(p) == 2)
    try:
        return {"id": f["fsid"], "slot": int(f["dev_item.devid"]),
                "generation": int(f["generation"])} if rc == 0 else None
    except (KeyError, ValueError):
        return None


def superblocks(pool):
    """{path: superblock} of every connected drive that carries the pool's id.

    Also asks btrfs for its drives: udev (and so lsblk) does not always notice that a blank drive became part of
    the pool by replacing another one.
    """
    paths = [n["path"] for _, n in devices.nodes_with("btrfs", pool["id"])]
    paths += [d["path"] for d in pool["devices"] if d["path"] and not d["missing"]]
    found = {p: superblock(p) for p in dict.fromkeys(paths)}
    return {p: sb for p, sb in found.items() if sb and sb["id"] == pool["id"]}


def newest(supers):
    """The drive that saw the pool's last change, so it is certainly part of the pool. supers: {path: superblock}"""
    return max(supers, key=lambda p: supers[p]["generation"]) if supers else None


def leftovers(pool):
    """Connected drives that carry the pool's id but are not part of it any more.

    They were unplugged when they were replaced or removed, so btrfs could not erase them. A replacement takes
    over the slot *and* the member UUID, so only the generation tells the two apart. A member that was merely
    unplugged for a while is not a leftover: its slot is still empty.
    """
    nodes = devices.nodes_with("btrfs", pool["id"])
    if not nodes or busy(pool):
        return []
    supers = superblocks(pool)
    if len(supers) < 2:
        return []
    top = newest(supers)
    if pool["mounted_at"]:
        slots = {d["slot"] for d in pool["devices"]}
    else:           # unmounted, `filesystem show` also lists removed drives; the pool itself knows better
        slots = {int(s) for s in chunk_layout(top).get("dev_uuids") or {}}
        if not slots:
            return []
    members = {d["slot"]: d["path"] for d in pool["devices"] if d["path"] and not d["missing"]}
    old = []
    for disk, n in nodes:
        sb = supers.get(n["path"])
        if not sb:
            continue
        current = top if sb["slot"] not in slots else members.get(sb["slot"])
        if current and current != n["path"] and supers.get(current) \
                and sb["generation"] < supers[current]["generation"]:
            old.append(devices.old_drive(disk, n, sb["slot"]))
    return old


def kv(text):
    fields = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def status(pool):
    old = leftovers(pool)
    members = [d for d in pool["devices"] if d["path"] not in {x["path"] for x in old}]
    present = [d for d in members if not d["missing"]]
    res = {"layout": chunk_layout(present[0]["path"]) if present else None, "check": None,
           "balance": None, "replace": None, "devices": members, "leftovers": old}
    lay = res["layout"] or {}
    for d in members:
        if not d.get("sub"):
            d["sub"] = (lay.get("dev_uuids") or {}).get(str(d["slot"]))
    mnt = pool["mounted_at"]
    if mnt:
        rc, so, se = capture("btrfs", "scrub", "status", mnt)
        res["check"] = {"raw": (so + se).strip(), "fields": kv(so), "never": "no stats available" in (so + se)}
        rc, so, se = capture("btrfs", "balance", "status", mnt)
        raw = (so + se).strip()
        res["balance"] = {"raw": raw, "running": "No balance found" not in raw and bool(re.search(r"running|paused", raw))}
        rc, so, se = capture("btrfs", "replace", "status", "-1", mnt)
        res["replace"] = {"raw": (so + se).strip()}
    return res


# ----------------------------------------------------------------------------- actions

def mount_opts(conf, pool=None, degraded=False):
    return ("degraded," if degraded else "") + conf["MOUNT_OPTS_BTRFS"]


def fstab_spec(pool):
    return f"UUID={pool['id']}", "btrfs"


def require_mounted(pool):
    if not pool["mounted_at"]:
        die("the pool is not mounted")
    return pool["mounted_at"]


def busy(pool):
    """The running exclusive operation (balance, replace, device add/remove...), or None."""
    try:
        with open(f"/sys/fs/btrfs/{pool['fs_uuid']}/exclusive_operation") as f:
            op = f.read().strip()
    except OSError:
        op = "none"
    if op not in ("none", ""):
        return op.replace("_", " ")
    if pool["mounted_at"]:
        rc, out, err = capture("btrfs", "balance", "status", pool["mounted_at"])
        if re.search(r"running|paused", out) and "No balance found" not in out:
            return "balance"
    return None


def require_idle(pool):
    """Refuse to start a second long operation; btrfs allows only one at a time."""
    op = busy(pool)
    if op:
        die(f"a {'rebalance' if op.startswith('balance') else op} is still running on this pool; "
            "wait for it to finish (or cancel it) and try again")


def check_create(label, opts, count):
    """Everything that can be wrong with a new pool, checked before its drives are erased."""
    check_label(label)
    data, meta = opts.get("data"), opts.get("metadata")
    if data not in PROFILES or meta not in METADATA_PROFILES:
        die("unsupported btrfs profile")
    need = PROFILES[data][0]
    if meta.startswith("raid1"):
        need = max(need, {"raid1": 2, "raid1c3": 3, "raid1c4": 4}[meta])
    if count < need:
        die(f"{data}/{meta} needs at least {need} drives")
    if not have("mkfs.btrfs"):
        die("mkfs.btrfs is not available (install btrfs-progs)")


def create(conf, label, opts, disks):
    data, meta = opts["data"], opts["metadata"]
    devs = [d["path"] for d in disks]
    print("$ mkfs.btrfs -f -L " + label + f" -d {data} -m {meta} " + " ".join(devs), flush=True)
    rc, out, err = capture("mkfs.btrfs", "-f", "-L", label, "-d", data, "-m", meta, *devs, timeout=600)
    print(out + err, flush=True)
    if rc != 0:
        die("mkfs.btrfs failed")
    m = re.search(r"^UUID:\s+(\S+)", out, re.M)
    if not m:
        die("could not read the new pool's id")
    pool_id = m.group(1)
    run("udevadm", "settle")
    run("btrfs", "device", "scan", check=False)
    mnt = mounts.mountpoint_for(pool_id, label, pool_id)
    mounts.mount(f"UUID={pool_id}", mnt, "btrfs", mount_opts(conf), give_to_user=True)
    return pool_id, mnt


def mount(conf, pool, degraded=False):
    if pool["mounted_at"]:
        die(f"already mounted at {pool['mounted_at']}")
    # A drive unplugged while mounted stays registered under its old name (e.g. sdd while it is now sdg);
    # forget such stale entries, then register the drives that are really there.
    run("btrfs", "device", "scan", "--forget", check=False)
    run("btrfs", "device", "scan", check=False)
    # Not by UUID: a drive that was replaced while unplugged and is back has the same one, and mounting through
    # it fails with "File exists".
    source = newest(superblocks(pool))
    mounts.mount(source or f"UUID={pool['id']}", pool["mountpoint"], "btrfs", mount_opts(conf, degraded=degraded))


def stop_activity(pool):
    """A running scrub or rebalance keeps the pool busy, so it cannot be unmounted: stop the scrub (it can
    simply be started again) and pause the rebalance (btrfs continues it at the next mount)."""
    mnt = pool["mounted_at"]
    op = busy(pool) or ""
    if op and not op.startswith("balance"):
        die(f"a {op} is running on this pool; wait for it to finish before unmounting")
    if op == "balance":
        run("btrfs", "balance", "pause", mnt, check=False)
        print("Paused the rebalance; it continues when the pool is mounted again.", flush=True)
    # Just try it: `scrub status` of older btrfs-progs does not show a scrub in its first 5 seconds.
    if capture("btrfs", "scrub", "cancel", mnt)[0] == 0:
        print("Stopped the running scrub; start it again when convenient.", flush=True)


def unmount(pool):
    require_mounted(pool)
    stop_activity(pool)
    mounts.umount_all(pool["fs_uuid"])


def check_start(pool, repair=False):
    run("btrfs", "scrub", "start", require_mounted(pool))


def check_cancel(pool):
    run("btrfs", "scrub", "cancel", require_mounted(pool))


def balance(pool, mode, data=None, meta=None):
    mnt = require_mounted(pool)
    if mode in ("soft", "full"):
        require_idle(pool)
    if mode == "soft":
        if data not in PROFILES or meta not in METADATA_PROFILES:
            die("unsupported profile")
        run("btrfs", "balance", "start", "--bg", f"-dconvert={data},soft", f"-mconvert={meta},soft", mnt)
    elif mode == "full":
        run("btrfs", "balance", "start", "--bg", "--full-balance", mnt)
    elif mode == "cancel":
        run("btrfs", "balance", "cancel", mnt)
    else:
        die("unknown balance mode")


def reset_stats(pool):
    run("btrfs", "device", "stats", "-z", require_mounted(pool))


def check_add(pool):
    require_mounted(pool)


def add(conf, pool, disk, grow=False):
    mnt = require_mounted(pool)
    run("btrfs", "device", "add", "-f", disk["path"], mnt)
    if grow:
        run("btrfs", "balance", "start", "--bg", "--full-balance", mnt)


def check_replace(pool, old, disk):
    """Everything btrfs would refuse, checked before the new drive is erased."""
    require_mounted(pool)
    if not re.fullmatch(r"[1-9]\d{0,4}", old):
        die("unknown drive slot")
    member = next((d for d in pool["devices"] if d["slot"] == int(old)), None)
    if not member:
        die("unknown drive slot")
    if int(disk.get("size") or 0) < (member["size"] or 0):          # a missing drive's size can be unknown (0)
        die(f"{disk['path']} is smaller than the drive it would replace")


def replace(conf, pool, old, disk):
    mnt = require_mounted(pool)
    run("btrfs", "replace", "start", "-f", old, disk["path"], mnt)


def use_full_size(pool):
    """A larger replacement is used only up to the size of the drive it replaced, until it is told to grow."""
    mnt = require_mounted(pool)
    grown = False
    for d in pool["devices"]:
        disk = devices.disk_of(d["path"]) if d["path"] and not d["missing"] else None
        full = next((int(n.get("size") or 0) for n in devices.walk(disk) if n["path"] == d["path"]), 0) if disk else 0
        if full > d["size"] * 1.01:
            run("btrfs", "filesystem", "resize", f"{d['slot']}:max", mnt)
            grown = True
    if not grown:
        print("The pool already uses all of every drive.", flush=True)


def remove_missing(pool):
    run("btrfs", "device", "remove", "missing", require_mounted(pool))


def destroy(conf, pool):
    mounts.umount_all(pool["fs_uuid"])
    devices.wipe_members([d["path"] for d in pool["devices"] if not d["missing"]], conf)
    run("btrfs", "device", "scan", "--forget", check=False)


def file_manager_rule(pool, shown_sub):
    if shown_sub not in {d.get("sub") for d in pool["devices"]}:
        die("that drive is not part of the pool")
    return udev.btrfs_rule(pool["id"], pool["label"], shown_sub)


def safe_find(pool_id):
    try:
        return find(pool_id)
    except Abort:
        return None


def mount_source_dev(pool):
    """Device path the kernel reports for the mounted pool (what file managers attach it to)."""
    if not pool["mounted_at"]:
        return None
    rc, out, _ = capture("findmnt", "-n", "-o", "SOURCE", "--mountpoint", pool["mounted_at"])
    return os.path.realpath(out.strip().split("[")[0]) if rc == 0 and out.strip() else None
