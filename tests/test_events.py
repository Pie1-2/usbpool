# SPDX-License-Identifier: GPL-3.0-or-later
"""Kernel messages must be attributed to the drive they are about, although names and ports are reused."""
import unittest

from tests import _paths  # noqa: F401
from usbpool import system


def log(*msgs):
    return "\n".join(f"2026-12-17T19:{i // 60:02}:{i % 60:02}+01:00 host kernel: {m}" for i, m in enumerate(msgs))


def plug(port, host, name, serial="A1", ids="idVendor=0480, idProduct=0826", driver="usb-storage", number=2):
    return [f"usb {port}: new SuperSpeed USB device number {number} using xhci_hcd",
            f"usb {port}: New USB device found, {ids}, bcdDevice= 0.00",
            f"usb {port}: New USB device strings: Mfr=2, Product=3, SerialNumber={1 if serial else 0}",
            *([f"usb {port}: SerialNumber: {serial}"] if serial else []),
            f"scsi host{host}: " + (f"usb-storage {port}:1.0" if driver == "usb-storage" else driver),
            f"sd {host}:0:0:0: [{name}] 1953525168 512-byte logical blocks: (1.00 TB/932 GiB)",
            f"sd {host}:0:0:0: [{name}] Attached SCSI disk"]


def unplug(port, host, name):
    return [f"usb {port}: USB disconnect, device number 2",
            f"sd {host}:0:0:0: [{name}] Synchronize Cache(10) failed: Result: hostbyte=DID_NO_CONNECT"]


def ioerr(name):
    return f"I/O error, dev {name}, sector 2048 op 0x0:(READ) flags 0x84700 phys_seg 16 prio class 3"


class Attribution(unittest.TestCase):
    def blamed(self, *msgs):
        """Names and ports that errors and warnings are attributed to."""
        return [sorted(e["devs"] | e["ports"] | e["fsdev"]) for e in system.parse_events(log(*msgs)) if e["sev"] != "ok"]

    def test_new_drive_does_not_inherit_the_name(self):
        """As it happened: a hard drive drops off as sdc, comes back as sdd, then a stick becomes sdc."""
        events = [*plug("4-3", 6, "sdc"), "usb 4-3: USB disconnect, device number 2", ioerr("sdc"),
                  "sd 6:0:0:0: [sdc] Synchronize Cache(10) failed: Result: hostbyte=DID_NO_CONNECT",
                  *plug("4-3", 7, "sdd", number=3),
                  "Buffer I/O error on dev sdc1, logical block 176160810, lost async page write"]
        stick = plug("1-3", 6, "sdc", serial="S9", ids="idVendor=0781, idProduct=5567")
        self.assertEqual(self.blamed(*events, *stick), [["sdd"]] * 3)
        self.assertEqual(self.blamed(*events, *stick, ioerr("sdc"))[-1], ["sdc"])

    def test_new_drive_does_not_inherit_the_port(self):
        bad = "usb 4-3: device descriptor read/64, error -71"
        first = [*plug("4-3", 6, "sdc"), bad, ioerr("sdc"), *unplug("4-3", 6, "sdc")]
        self.assertEqual(self.blamed(*first, *plug("4-3", 6, "sdc", serial="B2")), [[]] * 3)
        self.assertEqual(self.blamed(*first, *plug("4-3", 6, "sdc", serial=None)), [[]] * 3)

    def test_replugged_drive_keeps_its_history(self):
        first = [*plug("4-3", 6, "sdc"), ioerr("sdc"), "usb 4-3: reset SuperSpeed USB device number 2 using xhci_hcd",
                 *unplug("4-3", 6, "sdc")]
        self.assertEqual(self.blamed(*first, *plug("2-1", 8, "sdf")), [["sdf"], ["2-1"], ["sdf"]])

    def test_errors_while_connecting_belong_to_the_new_drive(self):
        first = [*plug("4-3", 6, "sdc"), *unplug("4-3", 6, "sdc")]
        retry = ["usb 4-3: new SuperSpeed USB device number 3 using xhci_hcd",
                 "usb 4-3: device descriptor read/64, error -71"]
        self.assertEqual(self.blamed(*first, *retry, *plug("4-3", 6, "sdc", serial="B2", number=4))[-1], ["4-3"])

    def test_shared_serial_is_not_trusted(self):
        a, b = plug("1-1", 6, "sdc", serial="SAME"), plug("1-2", 7, "sdd", serial="SAME")
        gone = [ioerr("sdc"), *unplug("1-1", 6, "sdc")]
        self.assertEqual(self.blamed(*a, *b, *gone, *plug("1-1", 6, "sde", serial="SAME")), [["sdc"], ["sdc"]])
        self.assertEqual(self.blamed(*a, *b, *gone, *plug("1-4", 6, "sdc", serial="OTHER")), [[], []])

    def test_uas_drive(self):
        first = [*plug("4-3", 6, "sdc", driver="uas"), ioerr("sdc"), *unplug("4-3", 6, "sdc")]
        self.assertEqual(self.blamed(*first, *plug("4-3", 6, "sdd", driver="uas")), [["sdd"], ["sdd"]])
        self.assertEqual(self.blamed(*first, *plug("4-3", 6, "sdc", driver="uas", serial="B2")), [[], []])

    def test_two_drives_in_one_enclosure(self):
        second = "sd 6:0:0:1: [sdd] Attached SCSI disk"
        first = [*plug("4-3", 6, "sdc"), second, ioerr("sdd"), "usb 4-3: USB disconnect, device number 2"]
        back = [*plug("4-3", 7, "sde"), "sd 7:0:0:1: [sdf] Attached SCSI disk"]
        self.assertEqual(self.blamed(*first, *back), [["sdf"]])

    def test_attached_before_the_log_starts(self):
        self.assertEqual(self.blamed(ioerr("sdc"), "sd 6:0:0:0: [sdc] tag#0 timed out",
                                     "usb 4-3: reset SuperSpeed USB device number 2 using xhci_hcd"),
                         [["sdc"], ["sdc"], ["4-3"]])
        self.assertEqual(self.blamed(ioerr("sdc"), "sd 6:0:0:0: [sdc] tag#0 timed out",
                                     *plug("1-3", 7, "sdc", serial="B2")), [[], []])

    def test_btrfs_and_md(self):
        btrfs = "BTRFS error (device sdc): bdev /dev/sdc errs: wr 1, rd 0, flush 0, corrupt 0, gen 0"
        swap = [*unplug("4-3", 6, "sdc"), *plug("4-3", 6, "sdc", serial="B2")]
        self.assertEqual(self.blamed(*plug("4-3", 6, "sdc"), btrfs), [["sdc"]])
        self.assertEqual(self.blamed(*plug("4-3", 6, "sdc"), btrfs, *swap)[0], [])
        fail = "md/raid:md127: Disk failure on sdc, disabling device."
        self.assertEqual(self.blamed(fail), [["md127", "sdc"]])
        self.assertEqual(self.blamed(fail, "md: md127 stopped."), [["sdc"]])

    def test_reboot_reassigns_everything(self):
        boot = "-- Boot 0123456789abcdef0123456789abcdef --"
        reset = "usb 4-3: reset SuperSpeed USB device number 2 using xhci_hcd"

        def events(*later):
            text = "\n".join([log(*plug("4-3", 6, "sdc"), ioerr("sdc"), reset, "md/raid:md127: Disk failure on sdc"),
                              boot, log(*later)])
            return [(sorted(e["devs"] | e["ports"] | e["fsdev"]), e["earlier"])
                    for e in system.parse_events(text) if e["sev"] != "ok"]
        # another drive at the same name and port
        self.assertEqual(events(*plug("4-3", 6, "sdc", serial="B2"), ioerr("sdc")), [([], True)] * 3 + [(["sdc"], False)])
        # the same drive elsewhere; it never logged a disconnect, but is not two drives with one serial
        self.assertEqual(events(*plug("2-1", 7, "sdf")), [(["sdf"], True), (["2-1"], True), (["sdf"], True)])

    def test_journal_covers_earlier_boots(self):
        self.assertNotIn("-k", system.JOURNAL_ARGS)         # implies the current boot only
        self.assertIn("_TRANSPORT=kernel", system.JOURNAL_ARGS)

    def test_journal_is_read_newest_first(self):
        msgs = [*plug("4-3", 6, "sdc"), ioerr("sdc"), *unplug("4-3", 6, "sdc"), *plug("1-3", 6, "sdc", serial="B2")]
        self.assertIn("--reverse", system.JOURNAL_ARGS)
        newest_first = "\n".join(reversed(log(*msgs).splitlines()))
        self.assertEqual(system.parse_journal(newest_first), system.parse_events(log(*msgs)))
        self.assertEqual([e["devs"] for e in system.parse_journal(newest_first) if e["sev"] == "bad"], [set()])


if __name__ == "__main__":
    unittest.main()
