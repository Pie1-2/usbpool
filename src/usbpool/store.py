# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-user state: known pools, drive names/colors, and the .usbpool.json file kept on each pool.

Drives are identified by their *member UUID* (udev ID_FS_UUID_SUB): unique per drive in a pool even when
cheap sticks or USB bridges report missing or duplicate serial numbers. Serials are only a fallback used
to recognise drives named by older versions.
"""
import json
import os

from .config import LEGACY_USER_CONF, POOL_FILE, USER_CONF

VERSION = 3


def _load(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def migrate(old):
    """Older config formats -> v3. v2: pools keyed by uuid with serial-keyed names; v1: single pool."""
    new = {"version": VERSION, "pools": {}, "forgotten": [], "selected": None, "known_drives": {}}
    if not old:
        return new
    if old.get("version") == VERSION:
        new.update(old)
        return new
    new["known_drives"] = dict(old.get("names") or old.get("sticks") or {})
    new["forgotten"] = list(old.get("forgotten") or [])
    new["selected"] = old.get("selected")
    for pid, p in (old.get("pools") or {}).items():
        m = p.get("meta") or {}
        new["pools"][pid] = {
            "type": "btrfs", "label": p.get("label") or "",
            "meta": {"members": {}, "slots": {},
                     "legacy_serials": dict(m.get("sticks") or {}),
                     "legacy_slots": dict(m.get("devids") or {}),
                     "profiles": {"data": m.get("data_profile"), "metadata": m.get("metadata_profile")},
                     "total_devices": m.get("total_devices")}}
    return new


class Store:
    def __init__(self, path=USER_CONF):
        self.path = path
        old = _load(path)
        if old is None and path == USER_CONF:
            old = _load(LEGACY_USER_CONF)
        self.data = migrate(old)
        if old is None or old.get("version") != VERSION:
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
        """Name/color for a pool member, falling back to names from older versions."""
        m = self.meta(pool_id)
        if sub and sub in m["members"]:
            return m["members"][sub]
        if slot is not None and str(slot) in m["slots"]:
            s = m["slots"][str(slot)]
            if s in m["members"]:
                return m["members"][s]
        if not serial and slot is not None:
            serial = m.get("legacy_slots", {}).get(str(slot))
        if serial:
            return m.get("legacy_serials", {}).get(serial) or self.data["known_drives"].get(serial) or {}
        return {}

    def remember(self, pool_id, sub, serial, slot):
        """Record which member sits in which slot; adopt names from older versions. Returns True on change."""
        if not sub:
            return False
        m = self.meta(pool_id)
        changed = False
        if slot is not None and m["slots"].get(str(slot)) != sub:
            m["slots"][str(slot)] = sub
            changed = True
        if sub not in m["members"]:
            legacy = self.drive(pool_id, None, serial=serial, slot=slot)
            if legacy:
                m["members"][sub] = dict(legacy)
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
        pf = _load(path)
        if pf and not m.get("dirty"):
            if pf.get("usbpool") == 1:      # v1 file: serial-keyed
                m.setdefault("legacy_serials", {}).update(pf.get("sticks") or {})
                m.setdefault("legacy_slots", {}).update(pf.get("devids") or {})
                if pf.get("data_profile"):
                    m["profiles"] = {"data": pf.get("data_profile"), "metadata": pf.get("metadata_profile")}
            else:
                for k in ("members", "slots"):
                    if isinstance(pf.get(k), dict):
                        m[k] = {**m[k], **pf[k]}
                if isinstance(pf.get("profiles"), dict) and pf["profiles"]:
                    m["profiles"] = pf["profiles"]
        want = {"usbpool": 2, "type": self.type(pool_id), "label": self.label(pool_id),
                "profiles": m.get("profiles") or {}, "members": m["members"], "slots": m["slots"]}
        writable = os.access(mnt, os.W_OK)
        if want != pf and writable:
            try:
                tmp = path + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(want, f, indent=2)
                os.replace(tmp, path)
            except OSError:
                writable = False
        if writable:
            m.pop("dirty", None)
        if json.dumps(m, sort_keys=True) != before:
            self.save()
        return writable
