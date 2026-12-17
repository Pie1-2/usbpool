# SPDX-License-Identifier: GPL-3.0-or-later
"""A drive's health follows this boot's kernel events; earlier ones are only listed."""
import os
import tempfile
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from usbpool import model, store, system

PID = "11111111-2222-3333-4444-555555555555"


class EarlierEvents(unittest.TestCase):
    def member(self, earlier):
        disk = {"name": "sdc", "path": "/dev/sdc", "type": "disk", "tran": "usb", "size": 1 << 35}
        event = {"ts": "", "msg": "I/O error, dev sdc", "devs": {"sdc"}, "ports": set(), "fsdev": set(),
                 "sev": model.BAD, "earlier": earlier}
        local = {"mounted": True, "mnt": "/mnt/p", "fs_uuid": PID, "degraded_mount": False, "usage": {},
                 "devinfo": {1: {"errors": {}, "missing": False}}, "profiles": {}, "open": True}
        status = {"found": True, "devices": [{"slot": 1, "path": "/dev/sdc", "size": 1 << 35, "missing": False}]}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(system, "udev_props", return_value={}), \
                mock.patch.object(system, "usb_info", return_value={}), \
                mock.patch.object(system, "mount_source", return_value=None), \
                mock.patch.object(system, "fstab_has", return_value=None):
            s = store.Store(os.path.join(d, "config.json"))
            s.add_pool(PID, "btrfs", "p")
            pool = model.build(PID, s, local, status, [event], [disk], {}, True)
        self.assertEqual(pool["events"], [event])           # listed either way
        return pool["members"][0]

    def test_health(self):
        now, before = self.member(False), self.member(True)
        self.assertEqual((now["health"], now["ev_bad"], now["ev_earlier"]), (model.WARN, 1, 0))
        self.assertEqual((before["health"], before["ev_bad"], before["ev_earlier"]), (model.OK, 0, 1))


if __name__ == "__main__":
    unittest.main()
