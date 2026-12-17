# SPDX-License-Identifier: GPL-3.0-or-later
"""Where pools are mounted, or should be."""
import json
import os
import re

from . import fstab
from .common import capture, chown_to_user, die, run


SAFE_PATH = r"/[\w./-]+"


def mounted_targets(fs_uuid):
    """Every place the filesystem is mounted, in mount order."""
    if not fs_uuid:
        return []
    rc, out, _ = capture("findmnt", "-J", "-l", "-o", "TARGET,UUID")      # JSON: paths may contain spaces
    try:
        return [m["target"] for m in json.loads(out)["filesystems"] if m.get("uuid") == fs_uuid]
    except (ValueError, KeyError):
        return []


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


def umount_all(fs_uuid):
    """Unmount the filesystem everywhere, newest mount first (it may be nested in an older one)."""
    for mnt in reversed(mounted_targets(fs_uuid)):
        run("umount", mnt)
