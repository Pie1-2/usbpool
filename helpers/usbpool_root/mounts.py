# SPDX-License-Identifier: GPL-3.0-or-later
"""Where pools are mounted, or should be."""
import os
import re

from . import fstab
from .common import capture, chown_to_user, die, run


def mounted_target(fs_uuid):
    if not fs_uuid:
        return None
    rc, out, _ = capture("findmnt", "-n", "-l", "-o", "TARGET,UUID")
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == fs_uuid:
            return parts[0]
    return None


def mountpoint_for(fs_uuid, label, pool_id):
    """Existing mount, else the fstab entry, else /mnt/<label> if free, else /mnt/usbpool-<id8>."""
    t = mounted_target(fs_uuid) or (fstab.target(f"UUID={fs_uuid}") if fs_uuid else None)
    if t:
        return t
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
    if not re.fullmatch(r"/[\w./-]+", mnt):
        die(f"unsupported mountpoint {mnt!r}")
    os.makedirs(mnt, exist_ok=True)
    run("mount", "-t", fstype, "-o", opts, source, mnt)
    if give_to_user:
        chown_to_user(mnt)


def umount(mnt):
    run("umount", mnt)
