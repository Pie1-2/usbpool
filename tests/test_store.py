# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import tempfile
import unittest

from tests import _paths  # noqa: F401
from usbpool import store

PID = "11111111-2222-3333-4444-555555555555"


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")

    def tearDown(self):
        self.dir.cleanup()

    def new(self, name="config.json"):
        s = store.Store(os.path.join(self.dir.name, name))
        s.add_pool(PID, "btrfs", "mypool")
        return s

    def test_names_survive_restart(self):
        s = self.new()
        s.set_drive(PID, "sub-a", "SER1", "Pink", "#e8559b")
        s.remember(PID, "sub-a", "SER1", 1)
        s2 = store.Store(self.path)
        self.assertEqual(s2.drive(PID, "sub-a")["name"], "Pink")
        self.assertEqual(s2.drive(PID, None, slot=1)["name"], "Pink")     # found by slot, e.g. before udev knows it
        self.assertEqual(s2.suggestion("SER1")["name"], "Pink")             # offered again for a new pool

    def test_duplicate_serials_do_not_collide(self):
        s = self.new()
        s.set_drive(PID, "sub-x", "SAME", "Red", "#d64545")
        s.set_drive(PID, "sub-y", "SAME", "Teal", "#1fa5a0")
        self.assertEqual(s.drive(PID, "sub-x")["name"], "Red")
        self.assertEqual(s.drive(PID, "sub-y")["name"], "Teal")

    def test_pool_file_roundtrip(self):
        s = self.new()
        s.set_drive(PID, "sub-a", "SER1", "Pink", "#e8559b")
        mnt = os.path.join(self.dir.name, "mnt")
        os.mkdir(mnt)
        self.assertTrue(s.sync_file(PID, mnt))
        with open(os.path.join(mnt, ".usbpool.json")) as f:
            pf = json.load(f)
        self.assertEqual(pf["usbpool"], 2)
        self.assertEqual(pf["members"]["sub-a"]["name"], "Pink")
        # another computer: empty local state picks the names up from the pool
        other = self.new("other.json")
        other.sync_file(PID, mnt)
        self.assertEqual(other.drive(PID, "sub-a")["name"], "Pink")

    def test_unknown_format_is_kept(self):
        with open(self.path, "w") as f:
            json.dump({"version": 99, "something": "else"}, f)
        s = store.Store(self.path)
        self.assertEqual(s.pools(), {})
        with open(self.path + ".unreadable") as f:
            self.assertEqual(json.load(f)["version"], 99)

    def test_forget(self):
        s = self.new()
        s.forget(PID)
        self.assertNotIn(PID, s.pools())
        self.assertIn(PID, s.data["forgotten"])
        s.add_pool(PID, "btrfs", "mypool")
        self.assertNotIn(PID, s.data["forgotten"])


if __name__ == "__main__":
    unittest.main()
