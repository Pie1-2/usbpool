# SPDX-License-Identifier: GPL-3.0-or-later
"""mdadm backend: Linux software RAID with ext4 or xfs on top."""
import glob
import os
import re
import time

from . import devices, mounts, udev
from .common import capture, check_label, die, have, run

TYPE = "mdadm"
# level -> (minimum drives, drive failures survived)
LEVELS = {"raid1": (2, 1), "raid5": (3, 1), "raid6": (4, 2), "raid10": (4, 1)}
FILESYSTEMS = {"ext4": "mkfs.ext4", "xfs": "mkfs.xfs"}


def colon(pool_id):
    """blkid-style array UUID (8-4-4-4-12) -> mdadm style (8:8:8:8)."""
    h = pool_id.replace("-", "")
    return ":".join(h[i:i + 8] for i in range(0, 32, 8))


def dashed(md_uuid):
    h = md_uuid.replace(":", "").replace("-", "").lower()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def kv(text):
    fields = {}
    for line in text.splitlines():
        if " : " in line:
            k, _, v = line.partition(" : ")
            fields[k.strip()] = v.strip()
    return fields


def parse_examine(text):
    f = kv(text)
    return {"uuid": dashed(f["Array UUID"]) if f.get("Array UUID") else None,
            "name": f.get("Name", "").split(" ")[0], "level": f.get("Raid Level"),
            "raid_devices": int(f["Raid Devices"]) if f.get("Raid Devices", "").isdigit() else None,
            "dev_uuid": dashed(f["Device UUID"]) if f.get("Device UUID") else None,
            "role": f.get("Device Role", ""), "size_sectors": f.get("Avail Dev Size", "").split(" ")[0],
            "events": f.get("Events")}


def parse_detail(text):
    """`mdadm --detail /dev/mdX` -> summary + member table."""
    f = kv(text)
    res = {"uuid": dashed(f["UUID"]) if f.get("UUID") else None, "name": f.get("Name", "").split(" ")[0],
           "level": f.get("Raid Level"), "raid_devices": int(f.get("Raid Devices") or 0),
           "state": f.get("State", ""), "members": []}
    in_table = False
    for line in text.splitlines():
        if re.match(r"\s*Number\s+Major\s+Minor\s+RaidDevice\s+State", line):
            in_table = True
            continue
        if not in_table or not line.strip():
            continue
        m = re.match(r"\s*(-|\d+)\s+(\d+)\s+(\d+)\s+(-|\d+)\s+(.*?)\s*(/dev/\S+)?\s*$", line)
        if m:
            res["members"].append({"number": m.group(1), "slot": None if m.group(4) == "-" else int(m.group(4)),
                                   "state": m.group(5).strip(), "path": m.group(6)})
    return res


def active_arrays():
    """{dashed uuid: /dev/mdX} for assembled arrays."""
    arrays = {}
    for d in glob.glob("/sys/block/md*/md"):
        name = d.split("/")[3]
        rc, out, _ = capture("mdadm", "--detail", "--export", f"/dev/{name}")
        m = re.search(r"^MD_UUID=(\S+)", out, re.M)
        if m:
            arrays[dashed(m.group(1))] = f"/dev/{name}"
    return arrays


def scan():
    members = {}
    for path, size in _raid_members():
        rc, ex, _ = capture("mdadm", "--examine", path)
        info = parse_examine(ex)
        if not info["uuid"]:
            continue
        members.setdefault(info["uuid"], []).append({**info, "path": path, "size": size})
    active = active_arrays()
    pools = []
    for uuid in sorted(set(members) | set(active)):
        pools.append(_pool(uuid, members.get(uuid, []), active.get(uuid)))
    return pools


def _raid_members():
    out = []
    for disk in devices.lsblk():
        for n in devices.walk(disk):
            if n.get("fstype") == "linux_raid_member":
                out.append((n["path"], int(n.get("size") or 0)))
    return out


def _pool(uuid, members, md_dev):
    label = (members[0]["name"] if members else "") or ""
    label = label.split(":")[-1]
    level = members[0]["level"] if members else None
    raid_devices = members[0]["raid_devices"] if members else None
    devs = []
    detail = None
    if md_dev:
        rc, out, _ = capture("mdadm", "--detail", md_dev)
        detail = parse_detail(out)
        raid_devices = detail["raid_devices"] or raid_devices
        label = (detail["name"] or label).split(":")[-1]
    # An array that is assembled but not running (too few of its drives are there) has no usable member list;
    # its drives are then described by what is stored on them, as for an array that is not assembled.
    if detail and detail["members"]:
        level = detail["level"] or level
        for mem in detail["members"]:
            path = mem["path"]
            size = next((m["size"] for m in members if m["path"] == path), 0)
            sub = next((m["dev_uuid"] for m in members if m["path"] == path), None)
            devs.append({"slot": mem["slot"], "path": path, "size": size, "used": None, "sub": sub,
                         "state": mem["state"], "missing": path is None or "removed" in mem["state"]})
        present_slots = {d["slot"] for d in devs if not d["missing"]}
        for slot in range(raid_devices or 0):
            if slot not in present_slots and not any(d["slot"] == slot for d in devs):
                devs.append({"slot": slot, "path": None, "size": 0, "used": None, "sub": None,
                             "state": "missing", "missing": True})
    else:
        for m in members:
            role = m["role"]
            slot = int(role.split()[-1]) if re.search(r"\d+$", role) else None
            devs.append({"slot": slot, "path": m["path"], "size": m["size"], "used": None, "sub": m["dev_uuid"],
                         "state": role, "missing": False})
        for slot in range(raid_devices or 0):
            if not any(d["slot"] == slot for d in devs):
                devs.append({"slot": slot, "path": None, "size": 0, "used": None, "sub": None,
                             "state": "missing", "missing": True})
    devs.sort(key=lambda d: (d["slot"] is None, d["slot"] if d["slot"] is not None else 99))
    fs_uuid = fstype = None
    if md_dev:
        rc, out, _ = capture("blkid", "-o", "export", md_dev)
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        fs_uuid, fstype = props.get("UUID"), props.get("TYPE")
    mounted = mounts.mounted_target(fs_uuid)
    present = [d for d in devs if not d["missing"]]
    return {"type": TYPE, "id": uuid, "label": label, "level": level, "total_devices": raid_devices,
            "devices": devs, "some_missing": len(present) < (raid_devices or len(present)),
            "md_dev": md_dev, "fs_uuid": fs_uuid, "fstype": fstype, "fs_used": None,
            "mounted_at": mounted, "mountpoint": mounts.mountpoint_for(fs_uuid, label, uuid),
            "detail_state": (detail or {}).get("state", "")}


def find(pool_id):
    return next((p for p in scan() if p["id"] == pool_id), None)


def leftovers(pool):
    """Connected drives that carry the array's id but are not part of it any more: they were unplugged when
    they were replaced. Only reported while the array runs with all of its drives; otherwise a drive that is
    not in the array may just have come back."""
    if not pool["md_dev"]:
        return []
    try:
        with open(f"/sys/block/{os.path.basename(os.path.realpath(pool['md_dev']))}/md/degraded") as f:
            if f.read().strip() != "0":
                return []
    except OSError:                 # not running
        return []
    members = {d["path"] for d in pool["devices"]}
    return [devices.old_drive(disk, n) for disk, n in devices.nodes_with("linux_raid_member", pool["id"])
            if n["path"] not in members]


def status(pool):
    res = {"check": None, "layout": None, "leftovers": leftovers(pool)}
    if pool["md_dev"]:
        name = os.path.basename(os.path.realpath(pool["md_dev"]))
        base = f"/sys/block/{name}/md"

        def rd(p):
            try:
                with open(f"{base}/{p}") as f:
                    return f.read().strip()
            except OSError:
                return None
        res["check"] = {"sync_action": rd("sync_action"), "sync_completed": rd("sync_completed"),
                        "mismatch_cnt": rd("mismatch_cnt"), "last_sync_action": rd("last_sync_action")}
    return res


# ----------------------------------------------------------------------------- actions

def mount_opts(conf, pool=None, degraded=False):
    return conf["MOUNT_OPTS"]


def fstab_spec(pool):
    if not pool.get("fs_uuid"):
        die("start (mount) the pool once so its filesystem can be identified")
    return f"UUID={pool['fs_uuid']}", pool.get("fstype") or "auto"


def _sysfs(md_dev, attr, value):
    name = os.path.basename(os.path.realpath(md_dev))
    path = f"/sys/block/{name}/md/{attr}"
    print(f"$ echo {value} > {path}", flush=True)
    with open(path, "w") as f:
        f.write(value + "\n")


def require_running(pool):
    if not pool["md_dev"]:
        die("the pool is not started; mount it first")
    return pool["md_dev"]


def require_idle(pool):
    """Adding, replacing or reshaping must wait until a resync/rebuild/reshape has finished."""
    md = pool.get("md_dev")
    if not md:
        return
    name = os.path.basename(os.path.realpath(md))
    try:
        with open(f"/sys/block/{name}/md/sync_action") as f:
            action = f.read().strip()
    except OSError:
        return
    if action in ("resync", "recover", "reshape", "frozen"):
        text = {"resync": "an initial sync/resync", "recover": "a rebuild", "reshape": "a reshape",
                "frozen": "a paused sync"}[action]
        die(f"{text} is still running on this pool; wait for it to finish and try again")


def require_mounted(pool):
    if not pool["mounted_at"]:
        die("the pool is not mounted")
    return pool["mounted_at"]


def _wait_for(path, seconds=15):
    for _ in range(seconds * 4):
        if os.path.exists(path):
            return True
        time.sleep(0.25)
    return False


def check_create(label, opts, count):
    """Everything that can be wrong with a new pool, checked before its drives are erased."""
    level, fs = opts.get("level"), opts.get("filesystem")
    if level not in LEVELS:
        die("unsupported RAID level")
    if fs not in FILESYSTEMS or not have(FILESYSTEMS[fs]):
        die(f"filesystem {fs!r} is not available (install its tools)")
    check_label(label, fs)
    if count < LEVELS[level][0]:
        die(f"{level} needs at least {LEVELS[level][0]} drives")
    if not have("mdadm"):
        die("mdadm is not installed")
    if os.path.exists(f"/dev/md/{label}"):
        die(f"/dev/md/{label} already exists; pick another name")


def create(conf, label, opts, disks):
    level, fs = opts["level"], opts["filesystem"]
    devs = [d["path"] for d in disks]
    md = f"/dev/md/{label}"
    args = ["mdadm", "--create", md, "--run", f"--level={level}", f"--raid-devices={len(devs)}",
            "--metadata=1.2", "--bitmap=internal", f"--name={label}", "--homehost=any"]
    if level == "raid10":
        args.append("--layout=n2")
    run(*args, *devs)
    if not _wait_for(md):
        die(f"{md} did not appear")
    run("udevadm", "settle")
    if fs == "ext4":
        run("mkfs.ext4", "-F", "-L", label, "-E", "lazy_itable_init=1,lazy_journal_init=1", md)
    else:
        run("mkfs.xfs", "-f", "-L", label, md)
    run("udevadm", "settle")
    pool = find(_uuid_of(md))
    if not pool:
        die("the new array could not be found")
    mounts.mount(md, pool["mountpoint"], fs, mount_opts(conf), give_to_user=True)
    return pool["id"], pool["mountpoint"]


def _uuid_of(md):
    rc, out, _ = capture("mdadm", "--detail", "--export", md)
    m = re.search(r"^MD_UUID=(\S+)", out, re.M)
    if not m:
        die("could not read the new array's id")
    return dashed(m.group(1))


def start(pool, degraded=False):
    """Assemble (start) the array if needed; returns the md device."""
    # udev assembles md arrays by itself when their drives appear, so the array may have been
    # (partly) assembled since the pool was looked up: wait for udev, then look again.
    capture("udevadm", "settle")
    md = active_arrays().get(pool["id"]) or pool["md_dev"]
    if md and os.path.exists(md):
        name = os.path.basename(os.path.realpath(md))
        try:
            with open(f"/sys/block/{name}/md/array_state") as f:
                state = f.read().strip()
        except OSError:
            state = ""
        if state not in ("inactive", "clear", ""):
            return md                                   # already running
        if degraded:
            run("mdadm", "--run", md)
            return md
        run("mdadm", "--stop", md)                      # half-assembled: start over with every drive
    args = ["mdadm", "--assemble", "--scan", f"--uuid={colon(pool['id'])}"]
    if degraded:
        args.append("--run")
    run(*args)
    run("udevadm", "settle")
    md = active_arrays().get(pool["id"])
    if not md:
        die("the array did not start" + ("" if degraded else "; if a drive is missing, use Mount degraded"))
    return md


def mount(conf, pool, degraded=False):
    if pool["mounted_at"]:
        die(f"already mounted at {pool['mounted_at']}")
    md = start(pool, degraded)
    pool = find(pool["id"]) or pool
    mounts.mount(md, pool["mountpoint"], pool.get("fstype") or "auto", mount_opts(conf))


def unmount(pool):
    mounts.umount_all(pool["fs_uuid"])
    if pool["md_dev"]:
        run("mdadm", "--stop", pool["md_dev"])


def check_start(pool, repair=False):
    _sysfs(require_running(pool), "sync_action", "repair" if repair else "check")


def check_cancel(pool):
    _sysfs(require_running(pool), "sync_action", "idle")


def check_add(pool):
    require_running(pool)


def add(conf, pool, disk, grow=False):
    md = require_running(pool)
    run("mdadm", md, "--add", disk["path"])
    if grow:
        n = (pool["total_devices"] or 0) + 1
        run("mdadm", "--grow", md, f"--raid-devices={n}")
        print("The array is reshaping in the background. When it has finished, use "
              "'Grow filesystem' to make the new space usable.", flush=True)


def grow_fs(pool):
    mnt = require_mounted(pool)
    if pool.get("fstype") == "xfs":
        run("xfs_growfs", mnt)
    elif pool.get("fstype") == "ext4":
        run("resize2fs", pool["md_dev"])
    else:
        die("unknown filesystem")


def check_replace(pool, old, disk=None):
    """The member to replace, or None for a missing one. Checked before the new drive is erased."""
    require_running(pool)
    if old == "missing":
        return None
    member = next((d for d in pool["devices"] if d["path"] and d["path"] == old and not d["missing"]), None)
    return member or die("that drive is not a member of the pool")


def replace(conf, pool, old, disk):
    md = require_running(pool)
    member = check_replace(pool, old)
    if not member:
        run("mdadm", md, "--add", disk["path"])
        return
    state = member.get("state") or ""
    if "faulty" in state or "sync" not in state:
        # A failed (or not yet synced) member cannot be copied from: take it out and rebuild onto the new drive.
        print(f"{old} is not working ({state or 'unknown state'}); rebuilding onto the new drive instead.", flush=True)
        run("mdadm", md, "--fail", old, check=False)
        run("mdadm", md, "--remove", old)
        run("mdadm", md, "--add", disk["path"])
        return
    # Healthy member: copy it onto the new drive while it keeps working (redundancy is never reduced).
    run("mdadm", md, "--add-spare", disk["path"])
    run("mdadm", md, "--replace", old, "--with", disk["path"])


def remove_missing(pool):
    md = require_running(pool)
    run("mdadm", md, "--remove", "failed", check=False)
    run("mdadm", md, "--remove", "detached", check=False)


def destroy(conf, pool):
    paths = [d["path"] for d in pool["devices"] if d["path"] and not d["missing"]]
    unmount(pool)
    devices.wipe_members(paths, conf)       # zeroes the md superblock and every other signature


def file_manager_rule(pool, shown_sub=None):
    return udev.mdadm_rule(pool["id"], pool["label"], colon(pool["id"]))
