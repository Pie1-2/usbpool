# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from tests import _paths  # noqa: F401
from usbpool import dialogs, model, system

JOURNAL = """2026-12-01T10:00:00+0100 host kernel: usb 1-3: reset high-speed USB device number 18 using xhci_hcd
2026-12-01T10:00:01+0100 host kernel: BTRFS error (device sdd): bdev /dev/sde errs: wr 1, rd 0, flush 0, corrupt 0, gen 0
2026-12-01T10:00:02+0100 host kernel: sd 6:0:0:0: [sdf] Attached SCSI removable disk
2026-12-01T10:00:03+0100 host kernel: md/raid:md127: Disk failure on sdg, disabling device.
2026-12-01T10:00:04+0100 host kernel: [UFW BLOCK] IN=eth0 sd
"""


class Events(unittest.TestCase):
    def test_parse(self):
        ev = system.parse_events(JOURNAL)
        self.assertEqual(len(ev), 4)
        self.assertEqual((ev[0]["sev"], ev[0]["ports"]), ("warn", {"1-3"}))
        self.assertEqual((ev[1]["sev"], ev[1]["devs"]), ("bad", {"sde"}))
        self.assertEqual(ev[2]["sev"], "ok")
        self.assertEqual(ev[3]["sev"], "bad")


class Health(unittest.TestCase):
    def test_btrfs(self):
        self.assertEqual(model.member_health("btrfs", {"missing": True}, True)[0], model.BAD)
        self.assertEqual(model.member_health("btrfs", {"errors": {"write_errs": 2}}, True),
                         (model.BAD, "2 I/O errors"))
        self.assertEqual(model.member_health("btrfs", {"errors": {}, "ev_warn": 1}, True)[0], model.WARN)
        self.assertEqual(model.member_health("btrfs", {"errors": {}}, True), (model.OK, "Healthy"))
        self.assertEqual(model.member_health("btrfs", {}, False)[0], model.OFF)

    def test_md(self):
        self.assertEqual(model.member_health("mdadm", {"md_state": "faulty"}, True)[0], model.BAD)
        self.assertEqual(model.member_health("mdadm", {"md_state": "in_sync", "md_errors": 3}, True)[0], model.WARN)
        self.assertEqual(model.member_health("mdadm", {"md_state": "in_sync"}, True)[0], model.OK)


class Hardware(unittest.TestCase):
    def member(self, name, **usb):
        return {"name": name, "usb": usb, "missing": False}

    def tips(self, members, failures=1):
        out = []
        model._hardware_tips({"members": members, "failures": failures}, lambda s, t, a=None: out.append(t))
        return out

    def test_usb3_at_usb2(self):
        t = self.tips([self.member("A", version="3.20", speed="480", bus="1")])
        self.assertTrue(any("USB 2 speed" in x for x in t))

    def test_shared_bus_and_hub(self):
        t = self.tips([self.member("A", version="2.00", speed="480", bus="1", hub="1-2"),
                       self.member("B", version="2.00", speed="480", bus="1", hub="1-2")])
        self.assertTrue(any("share USB 2.0 bus" in x for x in t))
        self.assertTrue(any("same USB hub" in x for x in t))


class Diagnostics(unittest.TestCase):
    def test_masking(self):
        m = dialogs.Masker()
        t = m("serial AA0011223344556677 uuid 12345678-9abc-4def-8123-456789abcdef md 3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708 "
              "again 12345678-9abc-4def-8123-456789abcdef", serials=["AA0011223344556677"])
        self.assertNotIn("AA00112233", t)
        self.assertNotIn("12345678", t)
        self.assertNotIn("3f2a1b4c", t)
        self.assertEqual(t.count("<uuid1>"), 2)


if __name__ == "__main__":
    unittest.main()
