# SPDX-License-Identifier: GPL-3.0-or-later
"""btrfs backend: one filesystem spread over all drives."""
import os
import re

from . import devices, mounts, udev
from .common import Abort, capture, check_label, die, run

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


def kv(text):
    fields = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def status(pool):
    present = [d for d in pool["devices"] if not d["missing"]]
    res = {"layout": chunk_layout(present[0]["path"]) if present else None, "check": None,
           "balance": None, "replace": None}
    lay = res["layout"] or {}
    for d in pool["devices"]:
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


def create(conf, label, opts, disks):
    check_label(label)
    data, meta = opts.get("data"), opts.get("metadata")
    if data not in PROFILES or meta not in METADATA_PROFILES:
        die("unsupported btrfs profile")
    need = PROFILES[data][0]
    if meta.startswith("raid1"):
        need = max(need, {"raid1": 2, "raid1c3": 3, "raid1c4": 4}[meta])
    if len(disks) < need:
        die(f"{data}/{meta} needs at least {need} drives")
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
    mounts.mount(f"UUID={pool['id']}", pool["mountpoint"], "btrfs", mount_opts(conf, degraded=degraded))


def scrub_running(mnt):
    rc, so, _ = capture("btrfs", "scrub", "status", mnt)
    return rc == 0 and kv(so).get("Status", "").lower() == "running"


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
    if scrub_running(mnt):
        run("btrfs", "scrub", "cancel", mnt, check=False)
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


def add(conf, pool, disk, grow=False):
    mnt = require_mounted(pool)
    run("btrfs", "device", "add", "-f", disk["path"], mnt)
    if grow:
        run("btrfs", "balance", "start", "--bg", "--full-balance", mnt)


def replace(conf, pool, old, disk):
    mnt = require_mounted(pool)
    if not re.fullmatch(r"[1-9]\d{0,4}", old) or int(old) not in {d["slot"] for d in pool["devices"]}:
        die("unknown drive slot")
    run("btrfs", "replace", "start", "-f", old, disk["path"], mnt)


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
