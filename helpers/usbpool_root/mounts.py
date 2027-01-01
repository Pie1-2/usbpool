# SPDX-License-Identifier: GPL-3.0-or-later
"""Where pools are mounted, or should be."""
import fcntl
import json
import os
import re
import time
import uuid

from . import fstab
from .common import UUID_RE, capture, chown_to_user, die, run


SAFE_PATH = r"/[\w./-]+"
BTRFS_IOC_FS_INFO = 0x8400941f      # _IOR(0x94, 31, struct btrfs_ioctl_fs_info_args): 1024 bytes, fsid at 16


def btrfs_fsid(path):
    """The id of the btrfs filesystem mounted at path, asked from the filesystem itself."""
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
    unaccounted for, it is that one.
    """
    rc, out, _ = capture("findmnt", "-J", "-l", "-o", "TARGET,UUID,FSTYPE")      # JSON: paths may contain spaces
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


def mounted_targets(fs_uuid):
    """Every place the filesystem is mounted, in mount order."""
    if not fs_uuid:
        return []
    return [t for t, u in mount_table() if u == fs_uuid]


def mounted_target(fs_uuid):
    return next(iter(mounted_targets(fs_uuid)), None)


def mountpoint_for(fs_uuid, label, pool_id):
    """Existing mount, else the fstab entry, else a default folder."""
    t = mounted_target(fs_uuid) or (fstab.target(f"UUID={fs_uuid}") if fs_uuid else None)
    return t or default_mountpoint(label, pool_id)


def boot_mountpoint(pool):
    """Where /etc/fstab should mount the pool: where it is now, unless fstab.add cannot write that path."""
    mnt = pool["mountpoint"]
    return mnt if re.fullmatch(SAFE_PATH, mnt) else default_mountpoint(pool["label"], pool["id"])


def default_mountpoint(label, pool_id):
    """/mnt/<label> if free, else /mnt/usbpool-<id8>."""
    fallback = f"/mnt/usbpool-{pool_id[:8]}"
    name = re.sub(r"[^A-Za-z0-9_-]", "", label or "")[:32]
    if not name:
        return fallback
    cand = f"/mnt/{name}"
    if cand in fstab.taken_targets() or os.path.ismount(cand):
        return fallback
    if os.path.exists(cand) and (not os.path.isdir(cand) or os.listdir(cand)):
        return fallback
    return cand


def mount(source, mnt, fstype, opts, give_to_user=False):
    """Mount; with give_to_user (fresh pools) the pool's top folder is handed to the invoking user."""
    if not re.fullmatch(SAFE_PATH, mnt):
        die(f"unsupported mountpoint {mnt!r}")
    os.makedirs(mnt, exist_ok=True)
    run("mount", "-t", fstype, "-o", opts, source, mnt)
    if give_to_user:
        chown_to_user(mnt)


def add_options(fs_uuid, opts):
    """Turn on mount options for a mounted filesystem, wherever it is mounted, without unmounting it."""
    for mnt in mounted_targets(fs_uuid):
        run("mount", "-o", ",".join(["remount"] + opts), mnt)


def umount_all(fs_uuid):
    """Unmount the filesystem everywhere, newest mount first (it may be nested in an older one)."""
    for mnt in reversed(mounted_targets(fs_uuid)):
        umount(mnt)


def umount(mnt, tries=5):
    """Unmount; while busy, wait a little (a stopped scrub takes a moment to let go), then say who uses it."""
    print(f"$ umount {mnt}", flush=True)
    err = ""
    for i in range(tries):
        rc, out, err = capture("umount", mnt)
        if rc == 0:
            return
        if "busy" not in (out + err).lower():
            break
        if i < tries - 1:
            time.sleep(1)
    users = mount_users(mnt)
    if users:
        die(f"{mnt} is still in use by {', '.join(users)}. Close those programs (in a terminal, leave that "
            "folder) and try again")
    die(f"{mnt} could not be unmounted: {err.strip() or 'umount failed'}")


def _inside(path, mnt):
    return path == mnt or path.startswith(mnt.rstrip("/") + "/")


def mount_users(mnt, proc="/proc"):
    """'name (pid N)' for every process with its working folder or an open file under mnt."""
    users = []
    try:
        pids = sorted((p for p in os.listdir(proc) if p.isdigit()), key=int)
    except OSError:
        return users
    for pid in pids:
        base = os.path.join(proc, pid)
        links = []
        for name in ("cwd", "root"):
            try:
                links.append(os.readlink(os.path.join(base, name)))
            except OSError:
                pass
        try:
            for fd in os.listdir(os.path.join(base, "fd")):
                try:
                    links.append(os.readlink(os.path.join(base, "fd", fd)))
                except OSError:
                    pass
        except OSError:
            pass
        if any(_inside(x, mnt) for x in links):
            try:
                with open(os.path.join(base, "comm")) as f:
                    name = f.read().strip()
            except OSError:
                name = "?"
            users.append(f"{name} (pid {pid})")
    return users
