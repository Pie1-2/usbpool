# SPDX-License-Identifier: GPL-3.0-or-later
"""The pool list: pools that are not selected must not look healthy while a drive is missing."""
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from usbpool import model, system

PID = "30462a41-7f1a-4539-b2c7-14369e792ae8"


def detected(*names, md=None):
    return {"md": md, "disks": [{"name": n, "path": f"/dev/{n}", "uuid": PID} for n in names]}


class QuickStatus(unittest.TestCase):
    def status(self, ptype="btrfs", det=None, total=3, local=None, mounted=True, subs=None, devices=None):
        """devices: what /sys/fs/btrfs/<id>/devices lists. Drives in det are the ones that exist."""
        there = [d["name"] for d in (det or {}).get("disks", [])]
        with mock.patch.object(system, "btrfs_local", lambda u: local or {"open": False}), \
                mock.patch.object(system, "md_local", lambda n: (local if n else None) or {"open": False}), \
                mock.patch.object(system, "mounted_target", lambda u: "/mnt/p" if u and mounted else None), \
                mock.patch.object(system, "udev_props", lambda p: {"ID_FS_UUID_SUB": (subs or {}).get(p[5:])}), \
                mock.patch.object(system.os, "listdir", lambda p: devices or there), \
                mock.patch.object(system.os.path, "exists", lambda p: p.rpartition("/")[2] in there):
            return model.quick_status(PID, ptype, det, total)

    @staticmethod
    def btrfs(*missing, slots=(1, 2, 3)):
        return {"open": True, "devinfo": {s: {"errors": {}, "missing": s in missing} for s in slots}}

    def test_btrfs(self):
        three = detected("sda", "sdb", "sdc")
        self.assertEqual(self.status(det=three, local=self.btrfs()), (model.OK, "Mounted · 3 drives"))
        self.assertEqual(self.status(det=detected("sda", "sdb"), local=self.btrfs(3)), (model.BAD, "1 of 3 drives missing"))
        self.assertEqual(self.status(det=None, local=self.btrfs(1, 2, 3)), (model.BAD, "Drives unplugged"))

    def test_drive_gone_but_not_marked_as_missing(self):
        names = ["sda", "sdb", "sdc"]
        self.assertEqual(self.status(det=detected("sda", "sdb"), local=self.btrfs(), devices=names),
                         (model.BAD, "1 of 3 drives missing"))
        # A replacement is running: slot 0 is the new drive, slot 3 is still missing.
        local = self.btrfs(3, slots=(0, 1, 2, 3))
        self.assertEqual(self.status(det=detected("sda", "sdb", "sdd"), local=local)[0], model.BAD)

    def test_not_mounted(self):
        three, kw = detected("sda", "sdb", "sdc"), {"mounted": False}
        self.assertEqual(self.status(det=three, **kw), (model.OFF, "Not mounted · 3 drives"))
        self.assertEqual(self.status(det=None, **kw), (model.OFF, "Not connected"))
        # sdc is the old drive that sdb replaced; they share the member UUID
        subs = {"sda": "1", "sdb": "2", "sdc": "2"}
        self.assertEqual(self.status(det=three, subs=subs, **kw), (model.BAD, "1 of 3 drives missing"))
        self.assertEqual(self.status(det=detected("sda"), total=None, **kw), (model.OFF, "Not mounted · 1 drive"))

    def test_mdadm(self):
        md = {"name": "md127", "fs_uuid": "x"}
        local = {"open": True, "degraded": 0, "raid_disks": 3, "sync_action": "idle"}
        three, two = detected("sda", "sdb", "sdc", md=md), detected("sda", "sdb", md=md)
        self.assertEqual(self.status("mdadm", three, local=local), (model.OK, "Mounted · 3 drives"))
        local["degraded"] = 1
        self.assertEqual(self.status("mdadm", two, local=local), (model.BAD, "1 of 3 drives missing"))
        local["sync_action"] = "recover"
        self.assertEqual(self.status("mdadm", three, local=local), (model.WARN, "Rebuilding"))
        self.assertEqual(self.status("mdadm", detected("sda")), (model.BAD, "2 of 3 drives missing"))   # cannot run


if __name__ == "__main__":
    unittest.main()
