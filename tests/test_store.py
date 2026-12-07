# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import tempfile
import unittest

from tests import _paths  # noqa: F401
from usbpool import store

PID = "11111111-2222-3333-4444-555555555555"
OLD = {"version": 2, "selected": PID, "forgotten": [],
       "names": {"SER1": {"name": "Pink", "color": "#e8559b"}},
       "pools": {PID: {"label": "mypool", "meta": {
           "sticks": {"SER1": {"name": "Pink", "color": "#e8559b"}, "SER2": {"name": "Green", "color": "#3aa655"}},
           "devids": {"1": "SER1", "2": "SER2"}, "data_profile": "raid1", "metadata_profile": "raid1",
           "total_devices": 2}}}}


class Migration(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        with open(self.path, "w") as f:
            json.dump(OLD, f)

    def tearDown(self):
        self.dir.cleanup()

    def test_v2_to_v3_keeps_names(self):
        s = store.Store(self.path)
        self.assertEqual(s.data["version"], 3)
        self.assertEqual(s.type(PID), "btrfs")
        self.assertEqual(s.profiles(PID), {"data": "raid1", "metadata": "raid1"})
        # by serial (old way) ...
        self.assertEqual(s.drive(PID, None, serial="SER2")["name"], "Green")
        # ... and by slot when the serial is unknown
        self.assertEqual(s.drive(PID, None, slot=1)["name"], "Pink")

    def test_remember_rekeys_by_member_uuid(self):
        s = store.Store(self.path)
        s.remember(PID, "sub-a", "SER1", 1)
        s.remember(PID, "sub-b", None, 2)
        s2 = store.Store(self.path)
        self.assertEqual(s2.drive(PID, "sub-a")["name"], "Pink")
        self.assertEqual(s2.drive(PID, "sub-b")["name"], "Green")

    def test_duplicate_serials_do_not_collide(self):
        s = store.Store(self.path)
        s.set_drive(PID, "sub-x", "SAME", "Red", "#d64545")
        s.set_drive(PID, "sub-y", "SAME", "Teal", "#1fa5a0")
        self.assertEqual(s.drive(PID, "sub-x")["name"], "Red")
        self.assertEqual(s.drive(PID, "sub-y")["name"], "Teal")

    def test_pool_file_roundtrip(self):
        s = store.Store(self.path)
        s.set_drive(PID, "sub-a", "SER1", "Pink", "#e8559b")
        mnt = os.path.join(self.dir.name, "mnt")
        os.mkdir(mnt)
        self.assertTrue(s.sync_file(PID, mnt))
        with open(os.path.join(mnt, ".usbpool.json")) as f:
            pf = json.load(f)
        self.assertEqual(pf["usbpool"], 2)
        self.assertEqual(pf["members"]["sub-a"]["name"], "Pink")
        # another computer: empty local state picks the names up from the pool
        other = store.Store(os.path.join(self.dir.name, "other.json"))
        other.add_pool(PID, "btrfs", "mypool")
        other.sync_file(PID, mnt)
        self.assertEqual(other.drive(PID, "sub-a")["name"], "Pink")

    def test_v1_pool_file(self):
        s = store.Store(os.path.join(self.dir.name, "fresh.json"))
        s.add_pool(PID, "btrfs", "mypool")
        mnt = os.path.join(self.dir.name, "mnt1")
        os.mkdir(mnt)
        with open(os.path.join(mnt, ".usbpool.json"), "w") as f:
            json.dump({"usbpool": 1, "sticks": {"S9": {"name": "Blue", "color": "#3b7ddd"}},
                       "devids": {"3": "S9"}}, f)
        s.sync_file(PID, mnt)
        self.assertEqual(s.drive(PID, None, slot=3)["name"], "Blue")


if __name__ == "__main__":
    unittest.main()
