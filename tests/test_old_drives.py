# SPDX-License-Identifier: GPL-3.0-or-later
"""Drives that were replaced or removed while unplugged and are plugged in again, and arrays that do not run."""
import contextlib
import copy
import io
import json
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from tests.test_devices import CONF, U, Base, admin, node
from usbpool_root import btrfs, common, devices, mdadm, mounts, pools

SUPER = """superblock: bytenr=65536, device=/dev/{0}
---------------------------------------------------------
csum_type\t\t0 (crc32c)
fsid\t\t\t{3}
generation\t\t{2}
chunk_root_generation\t9
cache_generation\t7
dev_item.uuid\t\t80f51be7-e2e7-4026-905e-5fc2f3e90722
dev_item.fsid\t\taaaabbbb-0000-4cf6-ba34-000000000001 [match]
dev_item.devid\t\t{1}
"""

# `mdadm --detail` of an array with one of its three drives (mdadm 4.4)
INACTIVE = """/dev/md127:
           Version : 1.2
        Raid Level : raid5
     Total Devices : 1
       Persistence : Superblock is persistent

             State : inactive
    Active Devices : 0
   Working Devices : 1
    Failed Devices : 0
     Spare Devices : 1

              Name : any:t_md
              UUID : aaaabbbb:00004cf6:ba340000:00000001
            Events : 20

    Number   Major   Minor   RaidDevice

       -       8       16        -        /dev/sdb
"""


class Drives(unittest.TestCase):
    """Connected btrfs drives with the pool's id. self.sb: {name: (slot, generation)}"""

    def setUp(self):
        self.sb, self.tree_slots = {}, (1, 2, 3)
        self.unnoticed = set()          # drives with the pool's id that udev, and so lsblk, still takes for blank
        self.ids = {}                   # {name: filesystem id}, if it is not the pool's
        for target, name, new in ((btrfs, "capture", self.capture), (btrfs, "busy", lambda p: None),
                                  (devices, "lsblk", lambda *a: [node(n) if n in self.unnoticed else
                                                                 node(n, fstype="btrfs", uuid=U) for n in self.sb]
                                   + [node("sdx", fstype="btrfs", uuid="other")]),
                                  (devices, "diskseq", lambda n: "7")):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)

    def capture(self, *args, **_):
        if "dump-super" in args:
            name = args[-1].rpartition("/")[2]
            return (0, SUPER.format(name, *self.sb[name], self.ids.get(name, U)), "") if self.sb[name] \
                else (1, "", "bad magic")
        if "dump-tree" in args:
            return 0, "".join(f"\t\tdevid {s} total_bytes 1 bytes_used 1\n\t\tuuid 11111111-aaaa-4bbb-8ccc-00000000000{s}\n"
                              for s in self.tree_slots), ""
        return 1, "", ""

    def pool(self, mounted=True, **slots):
        return {"id": U, "fs_uuid": U, "mounted_at": "/mnt/p" if mounted else None, "mountpoint": "/mnt/p", "devices": [
            {"slot": int(s[1:]), "path": n and f"/dev/{n}", "missing": n is None, "size": 1} for s, n in slots.items()]}

    def old(self, *args, **kw):
        return [(x["path"], x["slot"], x["seq"]) for x in btrfs.leftovers(self.pool(*args, **kw))]

    def test_replaced_drive(self):
        self.sb = {"sda": (1, 13), "sdb": (2, 9), "sdc": (3, 13), "sdd": (2, 13)}
        for mounted in (True, False):
            self.assertEqual(self.old(mounted, s1="sda", s2="sdd", s3="sdc"), [("/dev/sdb", 2, "7")])

    def test_unplugged_member_is_not_old(self):
        self.sb = {"sda": (1, 13), "sdb": (2, 9), "sdc": (3, 13)}
        self.assertEqual(self.old(s1="sda", s2=None, s3="sdc"), [])            # back, but not taken in yet
        self.assertEqual(self.old(False, s1="sda", s2="sdb", s3="sdc"), [])    # unmounted: a normal member again

    def test_removed_drive(self):
        self.sb, self.tree_slots = {"sda": (1, 36), "sdb": (2, 36), "sdc": (3, 13)}, (1, 2)
        self.assertEqual(self.old(s1="sda", s2="sdb"), [("/dev/sdc", 3, "7")])
        self.assertEqual(self.old(False, s1="sda", s2="sdb", s3="sdc"), [("/dev/sdc", 3, "7")])
        status = btrfs.status(self.pool(False, s1="sda", s2="sdb", s3="sdc"))
        self.assertEqual([d["slot"] for d in status["devices"]], [1, 2])       # not shown as a member

    def test_replacement_that_udev_did_not_notice(self):
        self.sb, self.unnoticed = {"sda": (1, 13), "sdb": (2, 9), "sdd": (2, 13)}, {"sdd"}
        for mounted in (True, False):
            self.assertEqual(self.old(mounted, s1="sda", s2="sdd"), [("/dev/sdb", 2, "7")])

    def test_name_that_now_belongs_to_another_drive(self):
        self.sb, self.unnoticed = {"sda": (1, 13), "sdb": (2, 9), "sdd": (2, 99)}, {"sdd"}
        self.ids["sdd"] = "other"
        self.assertEqual(self.old(s1="sda", s2="sdd"), [])
        self.assertEqual(self.mount_source(), "/dev/sda")

    def test_nothing_is_called_old_when_in_doubt(self):
        pool = {"s1": "sda", "s2": "sdd"}
        self.sb = {"sda": (1, 13), "sdb": (2, 13), "sdd": (2, 13)}              # same generation
        self.assertEqual(self.old(**pool), [])
        self.sb = {"sda": (1, 13), "sdb": None, "sdd": (2, 13)}                 # unreadable
        self.assertEqual(self.old(**pool), [])
        self.sb, self.tree_slots = {"sda": (1, 13), "sdb": (2, 9)}, ()          # unmounted and no chunk tree
        self.assertEqual(self.old(False, s1="sda"), [])
        self.sb = {"sda": (1, 13), "sdb": (2, 9), "sdd": (2, 13)}
        with mock.patch.object(btrfs, "busy", lambda p: "device replace"):
            self.assertEqual(self.old(**pool), [])

    def mount_source(self):
        out = io.StringIO()
        with mock.patch.object(mounts, "mount") as mount, mock.patch.object(btrfs, "run"), contextlib.redirect_stdout(out):
            btrfs.mount(CONF, self.pool(False, s1="sda", s2="sdd"))
        return mount.call_args.args[0]

    def test_mounts_through_a_current_member(self):
        self.sb = {"sdb": (2, 9), "sda": (1, 13), "sdd": (2, 13)}
        self.assertEqual(self.mount_source(), "/dev/sda")
        self.sb, self.unnoticed = {"sdb": (2, 9), "sda": None, "sdd": (2, 13)}, {"sdd"}
        self.assertEqual(self.mount_source(), "/dev/sdd")       # not through the old drive sdb
        self.sb = {"sda": None, "sdb": None, "sdd": None}
        self.assertEqual(self.mount_source(), f"UUID={U}")


class EraseOld(Base):
    def erase(self, old, arg="/dev/sdz@7"):
        with mock.patch.object(btrfs, "leftovers", lambda p: old):
            admin.cmd_erase_old(btrfs, {"id": U}, arg, CONF)

    def test_only_an_old_drive_of_this_pool(self):
        self.disks["/dev/sdz"] = node(fstype="btrfs", uuid=U)
        self.refused("is not an old drive", self.erase, [])
        self.refused("is not an old drive", self.erase, [{"path": "/dev/sdy", "disk": "/dev/sdy"}])
        old = [{"path": "/dev/sdz", "disk": "/dev/sdz"}]
        self.refused("not the drive you picked", self.erase, old, "/dev/sdz@6")
        with mock.patch.dict(CONF, PROTECTED_SET={"ser_sdz"}):
            self.refused("protected list", self.erase, old)
        self.busy.add("/dev/sdz")
        self.refused("still in use", self.erase, old)
        self.busy.clear()
        self.erase(old)
        self.assertEqual(self.wiped(), ["/dev/sdz"])


class InactiveArray(unittest.TestCase):
    """One drive of a three-drive array: udev assembles it, but it cannot run."""

    def setUp(self):
        member = {"uuid": U, "name": "any:t_md", "level": "raid5", "raid_devices": 3, "dev_uuid": "sub", "events": "20",
                  "role": "Active device 1", "path": "/dev/sdb", "size": 1 << 32}
        for target, name, new in ((mdadm, "capture", lambda *a, **k: (0, INACTIVE, "") if a[1] == "--detail" else (2, "", "")),
                                  (mounts, "mounted_target", lambda u: None), (mounts, "mountpoint_for", lambda *a: "/mnt/t_md"),
                                  (devices, "disk_of", lambda p: node("sdb")), (devices, "system_disks", lambda: set())):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.pool = mdadm._pool(U, [member], "/dev/md127")

    def test_its_drive_is_found(self):
        self.assertEqual([(d["slot"], d["path"]) for d in self.pool["devices"]], [(0, None), (1, "/dev/sdb"), (2, None)])
        self.assertEqual((self.pool["label"], self.pool["level"], self.pool["total_devices"]), ("t_md", "raid5", 3))
        self.assertTrue(self.pool["some_missing"])
        self.assertIsNone(pools.pool_problem(self.pool, CONF))      # was: none of the pool's drives are connected

    def test_can_be_destroyed(self):
        with mock.patch.object(mdadm, "run") as run, mock.patch.object(devices, "wipe_members") as wipe:
            mdadm.destroy(CONF, self.pool)
        run.assert_called_once_with("mdadm", "--stop", "/dev/md127")
        wipe.assert_called_once_with(["/dev/sdb"], CONF)


class MdadmLeftovers(unittest.TestCase):
    def old(self, degraded, **kw):
        pool = {"id": U, "md_dev": "/dev/md127", "devices": [{"path": "/dev/sda"}, {"path": "/dev/sdd"}], **kw}
        blk = [node(n, fstype="linux_raid_member", uuid=U) for n in ("sda", "sdb", "sdd")]
        opened = mock.mock_open(read_data=degraded) if degraded is not None else mock.Mock(side_effect=FileNotFoundError)
        with mock.patch.object(devices, "lsblk", lambda *a: blk), mock.patch.object(devices, "diskseq", lambda n: "7"), \
                mock.patch("builtins.open", opened):
            return [x["path"] for x in mdadm.leftovers(pool)]

    def test_only_while_the_array_is_complete(self):
        self.assertEqual(self.old("0\n"), ["/dev/sdb"])
        self.assertEqual(self.old("1\n"), [])                       # it may be the missing one
        self.assertEqual(self.old(None), [])                        # not running
        self.assertEqual(self.old("0\n", md_dev=None), [])


class UseFullSize(unittest.TestCase):
    def grow(self, *sizes):
        pool = {"mounted_at": "/mnt/p", "devices": [{"slot": i, "path": f"/dev/sd{i}", "missing": False, "size": 4000}
                                                    for i in range(1, len(sizes) + 1)]
                + [{"slot": 9, "path": None, "missing": True, "size": 0}]}
        disks = {f"/dev/sd{i}": node(f"sd{i}", size=s) for i, s in enumerate(sizes, 1)}
        with mock.patch.object(devices, "disk_of", lambda p: copy.deepcopy(disks[p])), \
                mock.patch.object(btrfs, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            btrfs.use_full_size(pool)
        return [c.args[3] for c in run.call_args_list]

    def test_grows_only_larger_drives(self):
        self.assertEqual(self.grow(4000, 8000, 4001), ["2:max"])
        self.assertEqual(self.grow(4000), [])


class ChecksBeforeErasing(Base):
    """A command that cannot work is refused while the drives still hold their data."""

    def test_create(self):
        self.disks = {"/dev/sdz": node(), "/dev/sdy": node("sdy"), "/dev/md/taken": None}
        two = ["no", "/dev/sdz", "/dev/sdy"]
        with mock.patch.object(admin.pools, "scan", return_value=[]), mock.patch.object(btrfs, "have", lambda t: True), \
                mock.patch.object(mdadm, "have", lambda t: t != "mkfs.xfs"):
            for text, args in (("unsupported RAID level", ["mdadm", "p", "raid7", "ext4"]),
                               ("raid5 needs at least 3", ["mdadm", "p", "raid5", "ext4"]),
                               ("'xfs' is not available", ["mdadm", "p", "raid1", "xfs"]),
                               ("limits the name to 16", ["mdadm", "a" * 17, "raid1", "ext4"]),
                               ("already exists", ["mdadm", "taken", "raid1", "ext4"]),
                               ("unsupported btrfs profile", ["btrfs", "p", "raid7", "raid1"]),
                               ("needs at least 3", ["btrfs", "p", "raid1", "raid1c3"]),
                               ("may only use letters", ["btrfs", "a b", "raid1", "raid1"])):
                self.refused(text, admin.cmd_create, args + two, CONF)
        with mock.patch.object(btrfs, "have", lambda t: False):
            self.refused("mkfs.btrfs is not available", admin.cmd_create, ["btrfs", "p", "raid1", "raid1"] + two, CONF)

    def run_admin(self, pool, mod, *args):
        with mock.patch.object(admin.pools, "find", lambda *a: (mod, pool)), mock.patch.object(mod, "require_idle"), \
                mock.patch.object(admin, "load_conf", lambda: CONF), mock.patch.object(admin.os, "geteuid", lambda: 0), \
                mock.patch.object(admin.sys, "argv", ["usbpool-admin", *args]):
            admin.main()

    def test_add_and_replace(self):
        self.disks["/dev/sdz"] = node(size=8 << 30)
        pool = {"id": U, "fs_uuid": U, "mounted_at": "/mnt/p", "md_dev": None,
                "devices": [{"slot": 1, "path": "/dev/sda", "size": 16 << 30, "missing": False}]}
        self.refused("unknown drive slot", self.run_admin, pool, btrfs, "replace", U, "2", "/dev/sdz")
        self.refused("smaller than the drive", self.run_admin, pool, btrfs, "replace", U, "1", "/dev/sdz")
        self.refused("not started", self.run_admin, pool, mdadm, "replace", U, "missing", "/dev/sdz")
        self.refused("not started", self.run_admin, pool, mdadm, "add", U, "/dev/sdz")
        pool["md_dev"] = "/dev/md127"
        self.refused("not a member", self.run_admin, pool, mdadm, "replace", U, "/dev/sdq", "/dev/sdz")
        pool["mounted_at"] = None
        self.refused("not mounted", self.run_admin, pool, btrfs, "add", U, "/dev/sdz")


class SafeOptions(unittest.TestCase):
    """Programs on a pool must not get root rights."""

    def conf(self, text):
        with mock.patch.object(common, "open", mock.mock_open(read_data=text), create=True):
            return common.load_conf()

    def test_added_to_an_old_settings_file(self):
        conf = self.conf("MOUNT_OPTS_BTRFS=noatime,compress=zstd:1\nMOUNT_OPTS=noatime,nodev\n")
        self.assertEqual(btrfs.mount_opts(conf), "noatime,compress=zstd:1,nosuid,nodev")
        self.assertEqual(btrfs.mount_opts(conf, degraded=True), "degraded,noatime,compress=zstd:1,nosuid,nodev")
        self.assertEqual(mdadm.mount_opts(conf), "noatime,nodev,nosuid")
        self.assertEqual(self.conf("")["MOUNT_OPTS"], common.DEFAULTS["MOUNT_OPTS"])

    def test_can_be_turned_off(self):
        self.assertEqual(self.conf("MOUNT_OPTS=noatime,suid\n")["MOUNT_OPTS"], "noatime,suid,nodev")

    def test_secure_an_existing_pool(self):
        pool = {"id": U, "fs_uuid": U}
        found = json.dumps({"filesystems": [{"target": "/mnt/p", "uuid": U}, {"target": "/", "uuid": "root"}]})
        with mock.patch.object(admin.fstab, "add_options") as fstab, mock.patch.object(mounts, "run") as run, \
                mock.patch.object(mounts, "capture", lambda *a, **k: (0, found, "")):
            admin.cmd_secure(btrfs, pool, self.conf(""))
            fstab.assert_called_once_with(f"UUID={U}", ["nosuid", "nodev"])
            run.assert_called_once_with("mount", "-o", "remount,nosuid,nodev", "/mnt/p")
            run.reset_mock()
            admin.cmd_secure(btrfs, pool, self.conf("MOUNT_OPTS_BTRFS=suid,dev\n"))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
