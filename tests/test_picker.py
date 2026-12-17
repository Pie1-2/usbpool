# SPDX-License-Identifier: GPL-3.0-or-later
"""The GUI's drive list: what is offered, and how a picked drive is identified to the helper."""
import os
import tempfile
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from usbpool import app, dialogs, store, system


def disk(name, fstype=None):
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "tran": "usb", "size": 1 << 35, "rm": True,
            "fstype": fstype, "uuid": "abc" if fstype else None, "mountpoints": [None]}


class Candidates(unittest.TestCase):
    def found(self, *disks, seqs=None, specs=()):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(system, "lsblk_all", return_value=list(disks)), \
                mock.patch.object(system, "disk_seqs", return_value=seqs or {}), \
                mock.patch.object(system, "fstab_specs", return_value=set(specs)), \
                mock.patch.object(system, "load_sys_conf", return_value={"PROTECTED_SET": set()}), \
                mock.patch.object(system, "udev_props", return_value={}):
            return dialogs.candidates(store.Store(os.path.join(d, "config.json")))

    def test_sequence_number_is_passed_on(self):
        a, b = self.found(disk("sdx"), disk("sdy"), seqs={"sdx": "12"})
        self.assertEqual(dialogs.dev_arg(a), "/dev/sdx@12")
        self.assertEqual(dialogs.dev_arg(b), "/dev/sdy")          # kernel without diskseq

    def test_dormant_containers_not_offered(self):
        for fs in ("crypto_LUKS", "LVM2_member", "zfs_member", "swap"):
            self.assertIn("never erased", self.found(disk("sdx", fs))[0]["problem"])
        self.assertIsNone(self.found(disk("sdx", "vfat"))[0]["problem"])


class AfterDestroy(unittest.TestCase):
    OUT = "$ wipefs -a -f /dev/sdx\nWARNING: Delete the line.\nDRIVES=/dev/sdx@12 /dev/sdy\nOK"

    def run_it(self, out, answer=True):
        win = mock.Mock()
        win.confirm.return_value = answer
        with mock.patch.object(app.QMessageBox, "warning") as warning:
            app.MainWindow.after_destroy(win, "pid", "p", out)
        win.store.forget.assert_called_once_with("pid", remember=False)
        return win, warning

    def test_warns_and_powers_off(self):
        win, warning = self.run_it(self.OUT)
        self.assertIn("Delete the line.", warning.call_args.args[2])
        self.assertIn("(/dev/sdx, /dev/sdy)", win.confirm.call_args.args[1])
        self.assertEqual(win.admin.call_args.args[0], ["power-off", "/dev/sdx@12", "/dev/sdy"])

    def test_declined_or_nothing_to_offer(self):
        self.run_it(self.OUT, answer=False)[0].admin.assert_not_called()
        win, warning = self.run_it("OK")
        win.confirm.assert_not_called()
        warning.assert_not_called()


class Diagnostics(unittest.TestCase):
    def test_serials_in_kernel_messages_are_masked(self):
        text = "usb 4-3: New USB device strings: Mfr=2, SerialNumber=1\nusb 4-3: SerialNumber: BRIDGE01\n" \
               "usb 1-3: SerialNumber: KNOWN123\nserial KNOWN123"
        out = dialogs.Masker()(text, ["KNOWN123"])
        self.assertNotIn("BRIDGE01", out)
        self.assertNotIn("KNOWN123", out)
        self.assertIn("SerialNumber=1", out)
        self.assertEqual(out.count("<serial1>"), 2)


class System(unittest.TestCase):
    def test_fstab_notations(self):
        fstab = 'UUID="abc" /mnt/a btrfs defaults 0 0\nLABEL=My\\040Disk /b ext4 defaults 0 0\n'
        with mock.patch.object(system, "read", lambda p, d=None: fstab if p == "/etc/fstab" else d):
            self.assertEqual(system.fstab_specs(), {"UUID=abc", "LABEL=My Disk"})
            self.assertEqual(system.fstab_has("abc"), "/mnt/a")

    def test_mount_with_space(self):
        out = '{"filesystems": [{"target": "/", "uuid": null}, {"target": "/run/media/k/My Pool", "uuid": "abc"}]}'
        with mock.patch.object(system, "run", return_value=(0, out, "")):
            self.assertEqual(system.mounted_target("abc"), "/run/media/k/My Pool")
            self.assertIsNone(system.mounted_target("zzz"))
        with mock.patch.object(system, "run", return_value=(1, "", "")):
            self.assertIsNone(system.mounted_target("abc"))


if __name__ == "__main__":
    unittest.main()
