# SPDX-License-Identifier: GPL-3.0-or-later
"""Finding pools across backends, and deciding which ones usbpool may manage."""
from . import btrfs, devices, mdadm
from .common import check_uuid, die

BACKENDS = {"btrfs": btrfs, "mdadm": mdadm}


def pool_problem(pool, conf):
    """None if every connected drive of the pool is a USB drive usbpool may manage."""
    present = [d for d in pool["devices"] if not d["missing"] and d.get("path")]
    if not present:
        return "none of the pool's drives are connected"
    for d in present:
        why = devices.pool_drive_problem(devices.disk_of(d["path"]), conf)
        if why:
            return f"{d['path']} is {why}"
    return None


def stale(pool):
    """Still mounted although none of its drives are connected: they were unplugged while it was mounted."""
    return bool(pool.get("mounted_at")) and not any(not d["missing"] and d.get("path") for d in pool["devices"])


def scan(conf):
    out = []
    for name, mod in BACKENDS.items():
        if name == "mdadm" and not devices_have_mdadm():
            continue
        for p in mod.scan():
            p["usb_problem"] = pool_problem(p, conf)
            p["stale_mount"] = stale(p)
            out.append(p)
    return out


def devices_have_mdadm():
    from .common import have
    return have("mdadm")


def find(pool_id, conf, require_usb=True, allow_stale=False):
    """The pool and its backend. allow_stale: also a pool whose drives are all gone but that is still
    mounted, so that it can be unmounted (there is no drive left that could be the wrong one)."""
    check_uuid(pool_id)
    pool = btrfs.find(pool_id)
    mod = btrfs
    if pool is None and devices_have_mdadm():
        pool, mod = mdadm.find(pool_id), mdadm
    if pool is None:
        die("pool not found; are its drives plugged in?")
    if require_usb and not (allow_stale and stale(pool)):
        why = pool_problem(pool, conf)
        if why:
            die(f"{why}; usbpool only manages pools made of USB drives")
    return mod, pool
