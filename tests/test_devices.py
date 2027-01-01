# SPDX-License-Identifier: GPL-3.0-or-later
"""Which drives may be erased, what gets erased, and ejecting. No real device is ever opened."""
import contextlib
import copy
import errno
import importlib.util
import io
import json
import os
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests import _paths
from usbpool_root import btrfs, common, devices, mdadm, mounts

U = "aaaabbbb-0000-4cf6-ba34-000000000001"
CONF = {**common.DEFAULTS, "PROTECTED_SET": set()}
REAL_OPEN, REAL_CLOSE = open, os.close


def load_admin():
    path = os.path.join(_paths.ROOT, "helpers", "usbpool-admin")
    loader = SourceFileLoader("usbpool_admin", path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("usbpool_admin", loader))
    loader.exec_module(mod)
    return mod


admin = load_admin()


def node(name="sdz", **kw):
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "tran": "usb", "size": 1 << 36,
            "fstype": None, "uuid": None, "mountpoints": [None], **kw}


def partitioned():
    """An NTFS partition in use next to a pool member."""
    return node(children=[
        node("sdz1", type="part", tran=None, fstype="ntfs", uuid="N", mountpoints=["/mnt/photos"]),
        node("sdz2", type="part", tran=None, fstype="btrfs", uuid=U)])


class Base(unittest.TestCase):
    def setUp(self):
        self.disks = {}                 # path -> lsblk node of its disk
        self.seqs = {"sdz": "7", "sdy": "8"}
        self.busy = set()
        self.files = {}                 # /etc files
        self.commands = []
        self.written = []
        self.held = []                  # exclusively opened devices
        self.run_rc = {}
        for target, name, new in (
                (devices, "disk_of", lambda p: copy.deepcopy(self.disks.get(p))),
                (devices, "system_disks", lambda: set()),
                (devices, "udev_props", lambda p: {"ID_SERIAL": "ser_" + p[-3:]}),
                (devices, "capture", lambda *a, **k: (0, "", "")),
                (devices, "run", self.run_cmd), (mounts, "run", self.run_cmd),
                (btrfs, "run", self.run_cmd), (mdadm, "run", self.run_cmd),
                (devices, "diskseq", lambda n: self.seqs.get(n)),
                (devices, "open_unused", self.open_unused),
                (devices.os, "close", lambda fd: self.held.remove(fd) if isinstance(fd, str) else REAL_CLOSE(fd)),
                (mounts, "capture", lambda *a, **k: (1, "", "")),
                (btrfs, "capture", lambda *a, **k: (1, "", "")),
                (devices.time, "sleep", lambda s: None), (mounts.time, "sleep", lambda s: None),
                (devices.os.path, "exists", lambda p: p in self.disks)):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("builtins.open", self.open)
        p.start()
        self.addCleanup(p.stop)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def run_cmd(self, *args, check=True, **_):
        self.commands.append(args)
        return self.run_rc.get(args[0], 0)

    def open(self, path, *a, **k):
        if str(path).startswith("/sys/block/"):
            self.written.append((path, list(self.held)))
            return io.StringIO()
        if str(path).startswith("/etc/"):
            if path in self.files:
                return io.StringIO(self.files[path])
            raise FileNotFoundError(path)
        return REAL_OPEN(path, *a, **k)

    def open_unused(self, path):
        if path in self.busy:
            raise OSError(errno.EBUSY, "Device or resource busy")
        self.held.append(path)
        return path

    def wiped(self):
        return [c[-1] for c in self.commands if c[0] == "wipefs"]

    def refused(self, text, fn, *args, **kw):
        with self.assertRaises(common.Abort) as e:
            fn(*args, **kw)
        self.assertIn(text, str(e.exception))
        self.assertEqual(self.wiped(), [])


class Candidate(Base):
    def check(self, arg="/dev/sdz", **kw):
        return devices.check_candidate(arg, CONF, **kw)

    def test_plain_usb_drive_accepted(self):
        self.disks["/dev/sdz"] = node(fstype="vfat", uuid="1234-ABCD")
        self.assertEqual(self.check()["path"], "/dev/sdz")
        self.assertEqual(self.check("/dev/sdz@7")["diskseq"], "7")
        self.assertEqual(self.held, [])

    def test_basic_refusals(self):
        for text, d in (("not a USB drive", node(tran="sata")), ("smaller than 1 GiB", node(size=1 << 20)),
                        ("mounted at /mnt/photos", partitioned()),
                        ("drive of an mdadm array", node(fstype="linux_raid_member", uuid=U))):
            self.disks["/dev/sdz"] = d
            self.refused(text, self.check)
        self.refused("only whole USB disks", self.check, "/dev/sdz1")
        self.refused("only whole USB disks", self.check, "/dev/nvme0n1")

    def test_protected(self):
        self.disks["/dev/sdz"] = node()
        with mock.patch.dict(CONF, PROTECTED_SET={"ser_sdz"}):
            self.refused("protected list", self.check)

    def test_swapped_drive_refused(self):
        self.disks["/dev/sdz"] = node()
        self.refused("not the drive you picked", self.check, "/dev/sdz@6")
        self.refused("not the drive you picked", self.check, "/dev/sdz@")
        self.seqs.clear()               # identity requested but unknown
        self.refused("not the drive you picked", self.check, "/dev/sdz@7")

    def test_swap_between_check_and_wipe(self):
        self.disks["/dev/sdz"] = node()
        disk = self.check("/dev/sdz@7")
        self.seqs["sdz"] = "9"
        self.refused("unplugged or swapped", devices.wipe, disk)

    def test_dormant_containers_refused(self):
        for fs in ("crypto_LUKS", "LVM2_member", "zfs_member", "swap"):
            self.disks["/dev/sdz"] = node(children=[node("sdz1", type="part", fstype=fs, uuid="x")])
            self.refused("never erases", self.check)

    def test_unknown_user_of_the_drive_refused(self):
        self.disks["/dev/sdz"] = node()
        self.busy.add("/dev/sdz")
        self.refused("still in use", self.check)

    def test_fstab_notations(self):
        self.disks["/dev/sdz"] = node(fstype="ext4", uuid="abc", label="My Disk")
        for spec in ("UUID=abc", 'UUID="abc"', "UUID='abc'", "LABEL=My\\040Disk", "/dev/sdz"):
            self.files = {"/etc/fstab": f"{spec} /backup ext4 defaults 0 0\n"}
            self.refused("/etc/fstab", self.check)
        self.files = {"/etc/fstab": '# UUID="abc" /backup\nUUID="other" / ext4 defaults 0 0\n'}
        self.check()

    def test_create_refuses_before_erasing_anything(self):
        self.disks = {"/dev/sdz": node(), "/dev/sdy": node("sdy")}
        with mock.patch.object(admin.pools, "scan", return_value=[]), mock.patch.object(btrfs, "have", lambda t: True):
            self.refused("not the drive you picked", admin.cmd_create,
                         ["btrfs", "p", "raid1", "raid1", "no", "/dev/sdz@7", "/dev/sdy@1"], CONF)
            self.refused("listed twice", admin.cmd_create,
                         ["btrfs", "p", "raid1", "raid1", "no", "/dev/sdz", "/dev/sdz@7"], CONF)


class Destroy(Base):
    def pool(self, *paths):
        return {"id": U, "fs_uuid": U, "mounted_at": None, "md_dev": None,
                "devices": [{"path": p, "missing": p is None} for p in paths]}

    def test_other_partitions_are_kept(self):
        self.disks["/dev/sdz2"] = partitioned()
        for mod in (btrfs, mdadm):
            self.commands.clear()
            mod.destroy(CONF, self.pool("/dev/sdz2", None))
            self.assertEqual(self.wiped(), ["/dev/sdz2"])

    def test_whole_disk_member(self):
        self.disks["/dev/sdz"] = node(fstype="linux_raid_member", uuid=U)
        mdadm.destroy(CONF, self.pool("/dev/sdz"))
        self.assertEqual(self.commands[0], ("mdadm", "--zero-superblock", "--force", "/dev/sdz"))
        self.assertEqual(self.wiped(), ["/dev/sdz"])

    def test_nothing_erased_if_one_member_is_unsuitable(self):
        self.disks = {"/dev/sdz": node(fstype="btrfs", uuid=U), "/dev/sdy": node("sdy", tran="sata")}
        self.refused("refusing to erase", btrfs.destroy, CONF, self.pool("/dev/sdz", "/dev/sdy"))
        self.disks["/dev/sdy"] = node("sdy", fstype="btrfs", uuid=U)
        self.busy.add("/dev/sdy")
        self.refused("still in use", btrfs.destroy, CONF, self.pool("/dev/sdz", "/dev/sdy"))


class DestroyCommand(Base):
    """`usbpool-admin destroy`: what happens around the erasing, and powering the drives off afterwards."""

    def setUp(self):
        super().setUp()
        self.disks = {"/dev/sdz": node(fstype="btrfs", uuid=U), "/dev/sdy": node("sdy", fstype="btrfs", uuid=U)}
        self.pool = {"id": U, "fs_uuid": U, "label": "p", "mounted_at": None, "some_missing": False,
                     "devices": [{"path": "/dev/sdz", "missing": False}, {"path": "/dev/sdy", "missing": False}]}
        self.rule = admin.udev.rule_path(U)
        self.disks[self.rule] = None            # the rule file "exists"
        self.fstab_remove, self.udev_remove = mock.Mock(), mock.Mock()
        for target, name, new in ((admin.pools, "find", lambda *a: (btrfs, self.pool)),
                                  (admin.fstab, "remove", self.fstab_remove), (admin.udev, "remove", self.udev_remove)):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)

    def destroy(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            admin.cmd_destroy(U, "p", CONF)
        return out.getvalue()

    def test_clean_run(self):
        out = self.destroy()
        self.assertNotIn("WARNING", out)
        self.assertIn("DRIVES=/dev/sdz@7 /dev/sdy@8\n", out)
        self.fstab_remove.assert_called_once_with(f"UUID={U}")
        self.udev_remove.assert_called_once_with(U)

    def test_fstab_failure_does_not_stop_the_cleanup(self):
        for error in (common.Abort("the fstab check failed"), OSError(errno.EROFS, "Read-only file system")):
            self.udev_remove.reset_mock()
            self.fstab_remove.side_effect = error
            out = self.destroy()
            self.assertIn(f"WARNING: The pool's line in /etc/fstab could not be removed. Delete the line that "
                          f"starts with UUID={U}", out)
            self.udev_remove.assert_called_once_with(U)
            self.assertIn("DRIVES=", out)

    def test_udev_failure_is_a_warning(self):
        self.udev_remove.side_effect = OSError(errno.EROFS, "Read-only file system")
        self.assertIn(f"WARNING: {self.rule}", self.destroy())

    def test_failed_erase_is_still_an_error(self):
        self.busy.add("/dev/sdy")
        self.refused("still in use", self.destroy)
        self.fstab_remove.assert_not_called()

    def test_drive_in_use_otherwise_is_not_offered(self):
        self.disks["/dev/sdz2"] = partitioned()
        self.pool["devices"][0]["path"] = "/dev/sdz2"
        self.assertIn("DRIVES=/dev/sdy@8\n", self.destroy())

    def test_no_sequence_number(self):
        self.seqs.clear()
        self.assertIn("DRIVES=/dev/sdz /dev/sdy\n", self.destroy())

    def test_power_off(self):
        admin.cmd_power_off(["/dev/sdz@7", "/dev/sdy@8"], CONF)
        self.assertEqual([c[-1] for c in self.commands if c[:2] == ("udisksctl", "power-off")], ["/dev/sdz", "/dev/sdy"])

    def test_power_off_refusals(self):
        self.refused("not the drive you picked", admin.cmd_power_off, ["/dev/sdz@7", "/dev/sdy@1"], CONF)
        self.busy.add("/dev/sdy")
        self.refused("still in use", admin.cmd_power_off, ["/dev/sdz@7", "/dev/sdy@8"], CONF)
        self.disks["/dev/sdz"] = partitioned()
        self.refused("in use at /mnt/photos", admin.cmd_power_off, ["/dev/sdz@7"], CONF)
        self.disks["/dev/sdz"] = node(tran="sata")
        self.refused("not a USB drive", admin.cmd_power_off, ["/dev/sdz@7"], CONF)
        self.assertEqual(self.commands, [])


class Eject(Base):
    def setUp(self):
        super().setUp()
        self.targets = ["/run/media/k/My Pool", "/srv/sub"]
        findmnt = json.dumps({"filesystems": [{"target": "/", "uuid": "root"}]
                              + [{"target": t, "uuid": U} for t in self.targets]})
        p = mock.patch.object(mounts, "capture", lambda *a, **k: self.mount_cmd(findmnt, *a))
        p.start()
        self.addCleanup(p.stop)
        self.disks["/dev/sdz"] = node(fstype="btrfs", uuid=U, mountpoints=self.targets)
        self.pool = {"id": U, "fs_uuid": U, "mounted_at": self.targets[0],
                     "devices": [{"path": "/dev/sdz", "missing": False}]}

    def mount_cmd(self, findmnt, *args):
        if args[0] == "findmnt":
            return 0, findmnt, ""
        self.commands.append(args)
        return self.run_rc.get(args[0], 0), "", ""

    def test_mount_with_space_is_found(self):
        self.assertEqual(mounts.mounted_target(U), "/run/media/k/My Pool")
        self.assertIsNone(mounts.mounted_target("other"))
        self.assertIsNone(mounts.mounted_target(None))

    def test_unmounts_everywhere_then_powers_off(self):
        admin.cmd_eject(btrfs, self.pool)
        self.assertEqual(self.commands[:2], [("umount", "/srv/sub"), ("umount", "/run/media/k/My Pool")])
        self.assertEqual(self.commands[2][:2], ("udisksctl", "power-off"))

    def test_other_mounted_partition_refused_before_unmounting(self):
        self.disks["/dev/sdz2"] = partitioned()
        self.pool["devices"][0]["path"] = "/dev/sdz2"
        self.refused("in use at /mnt/photos", admin.cmd_eject, btrfs, self.pool)
        self.assertEqual(self.commands, [])

    def test_drive_still_in_use_is_never_detached(self):
        self.busy.add("/dev/sdz")
        self.run_rc["udisksctl"] = 1
        self.refused("still in use", admin.cmd_eject, btrfs, self.pool)
        self.assertFalse(devices.power_off("/dev/sdz"))
        self.assertEqual(self.written, [])

    def test_fallback_detaches_while_holding_the_drive(self):
        self.run_rc["udisksctl"] = 1
        self.assertTrue(devices.power_off("/dev/sdz"))
        self.assertEqual(self.written, [("/sys/block/sdz/device/delete", ["/dev/sdz"])])
        self.assertEqual(self.held, [])

    def test_drive_already_gone_counts_as_off(self):
        self.run_rc["udisksctl"] = 1
        self.assertTrue(devices.power_off("/dev/sdgone"))

    def test_failure_is_reported(self):
        with mock.patch.object(devices, "power_off", return_value=False):
            self.refused("could not be powered off", admin.cmd_eject, btrfs, self.pool)


class BootMountpoint(unittest.TestCase):
    def test_unsupported_path_falls_back(self):
        pool = {"id": U, "label": "My Pool", "mountpoint": "/mnt/ok"}
        self.assertEqual(mounts.boot_mountpoint(pool), "/mnt/ok")
        pool["mountpoint"] = "/run/media/k/My Pool"
        self.assertIn(mounts.boot_mountpoint(pool), ("/mnt/MyPool", "/mnt/usbpool-aaaabbbb"))


if __name__ == "__main__":
    unittest.main()
