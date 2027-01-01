# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-user state: known pools, drive names/colors, and the .usbpool.json file kept on each pool.

Drives are identified by their *member UUID* (udev ID_FS_UUID_SUB): unique per drive in a pool even when
cheap sticks or USB bridges report missing or duplicate serial numbers. Serials are only used to suggest a
name when a known stick goes into a new pool.
"""
import json
import os
import stat

from .config import POOL_FILE, USER_CONF

VERSION = 3
MAX_POOL_FILE = 1 << 20


def _load(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _load_untrusted(path):
    """Read a file from a pool, which may come from someone else: no links, pipes or huge files."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        try:
            st = os.fstat(fd)
            data = json.loads(f.read()) if stat.S_ISREG(st.st_mode) and st.st_size <= MAX_POOL_FILE else None
        except (OSError, ValueError, RecursionError):
            return None
    return data if isinstance(data, dict) else None


def fresh():
    return {"version": VERSION, "pools": {}, "forgotten": [], "selected": None, "known_drives": {}}


class Store:
    def __init__(self, path=USER_CONF):
        self.path = path
        data = _load(path)
        if data is not None and data.get("version") == VERSION:
            self.data = {**fresh(), **data}
            return
        if data is not None:            # unknown format: keep a copy instead of silently overwriting it
            os.replace(path, path + ".unreadable")
        self.data = fresh()
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- pools
    def pools(self):
        return self.data["pools"]

    def add_pool(self, pool_id, pool_type, label, save=True):
        p = self.data["pools"].setdefault(pool_id, {"type": pool_type, "label": label,
                                                    "meta": {"members": {}, "slots": {}, "profiles": {}}})
        p["type"] = pool_type or p.get("type") or "btrfs"
        if label:
            p["label"] = label
        if pool_id in self.data["forgotten"]:
            self.data["forgotten"].remove(pool_id)
        if save:
            self.save()

    def forget(self, pool_id, remember=True):
        self.data["pools"].pop(pool_id, None)
        if remember and pool_id not in self.data["forgotten"]:
            self.data["forgotten"].append(pool_id)
        if self.data.get("selected") == pool_id:
            self.data["selected"] = next(iter(self.data["pools"]), None)
        self.save()

    def pool(self, pool_id):
        return self.data["pools"].get(pool_id) or {}

    def label(self, pool_id):
        return self.pool(pool_id).get("label") or pool_id[:8]

    def type(self, pool_id):
        return self.pool(pool_id).get("type") or "btrfs"

    def meta(self, pool_id):
        m = self.data["pools"][pool_id].setdefault("meta", {})
        for k in ("members", "slots", "profiles"):
            m.setdefault(k, {})
        return m

    # ---------------------------------------------------------------- drives
    def drive(self, pool_id, sub, serial=None, slot=None):
        """Name/color for a pool member: by member UUID, or by the slot it was last seen in."""
        m = self.meta(pool_id)
        if sub and sub in m["members"]:
            return m["members"][sub]
        if slot is not None and m["slots"].get(str(slot)) in m["members"]:
            return m["members"][m["slots"][str(slot)]]
        return {}

    def remember(self, pool_id, sub, serial, slot):
        """Record which member sits in which slot. Returns True on change."""
        if not sub:
            return False
        m = self.meta(pool_id)
        changed = False
        if slot is not None and m["slots"].get(str(slot)) != sub:
            m["slots"][str(slot)] = sub
            changed = True
        if changed:
            m["dirty"] = True
            self.save()
        return changed

    def set_drive(self, pool_id, sub, serial, name, color):
        m = self.meta(pool_id)
        if sub:
            m["members"][sub] = {"name": name, "color": color}
        if serial:
            self.data["known_drives"][serial] = {"name": name, "color": color}
        m["dirty"] = True
        self.save()

    def suggestion(self, serial):
        return self.data["known_drives"].get(serial or "", {})

    def profiles(self, pool_id):
        return self.meta(pool_id).get("profiles") or {}

    def set_profiles(self, pool_id, profiles):
        m = self.meta(pool_id)
        if m.get("profiles") != profiles:
            m["profiles"] = profiles
            m["dirty"] = True
            self.save()

    # ---------------------------------------------------------------- the pool's own file
    def sync_file(self, pool_id, mnt):
        """Merge <pool>/.usbpool.json with the local cache. Returns True if the pool is writable for us."""
        path = os.path.join(mnt, POOL_FILE)
        m = self.meta(pool_id)
        before = json.dumps(m, sort_keys=True)
        pf = _load_untrusted(path)
        if pf and pf.get("usbpool") == 2:
            # Local changes not written yet win, but nothing the pool file knows is dropped: right after an
            # import, the local copy has only just noted the drives' slots and knows no names yet.
            dirty = m.get("dirty")
            for k in ("members", "slots"):
                if isinstance(pf.get(k), dict):
                    m[k] = {**pf[k], **m[k]} if dirty else {**m[k], **pf[k]}
            if isinstance(pf.get("profiles"), dict) and pf["profiles"] and not (dirty and m.get("profiles")):
                m["profiles"] = pf["profiles"]
        want = {"usbpool": 2, "type": self.type(pool_id), "label": self.label(pool_id),
                "profiles": m.get("profiles") or {}, "members": m["members"], "slots": m["slots"]}
        writable = os.access(mnt, os.W_OK)
        if want != pf and writable:
            try:
                tmp = path + ".tmp"
                if os.path.lexists(tmp):
                    os.remove(tmp)
                # "x": never write through a link someone put there; it could lead to one of the user's files.
                with open(tmp, "x") as f:
                    json.dump(want, f, indent=2)
                os.replace(tmp, path)
            except OSError:
                writable = False
        if writable:
            m.pop("dirty", None)
        if json.dumps(m, sort_keys=True) != before:
            self.save()
        return writable
