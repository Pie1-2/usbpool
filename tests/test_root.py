# SPDX-License-Identifier: GPL-3.0-or-later
"""Parsers and safety logic of the root helpers, against recorded command output."""
import os
import tempfile
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from usbpool_root import btrfs, common, fstab, mdadm, udev

SHOW = """Label: 'usbpool'  uuid: aaaabbbb-0000-4cf6-ba34-000000000001
\tTotal devices 3 FS bytes used 1932735283
\tdevid    1 size 30752636928 used 2181038080 path /dev/sdd
\tdevid    2 size 30752636928 used 2181038080 path /dev/sde
\tdevid    3 size 30752636928 used 1107296256 path /dev/sdf

Label: none  uuid: 0a0a0a0a-1111-2222-3333-444444444444
\tTotal devices 2 FS bytes used 1000
\tdevid    1 size 10737418240 used 0 path /dev/sdx
\t*** Some devices missing
"""

CHUNKS = """\titem 0 key (DEV_ITEMS DEV_ITEM 1) itemoff 16185 itemsize 98
\t\tdevid 1 total_bytes 30752636928 bytes_used 2181038080
\t\tio_align 4096 io_width 4096 sector_size 4096 type 0
\t\tuuid 11111111-aaaa-4bbb-8ccc-000000000001
\t\tfsid aaaabbbb-0000-4cf6-ba34-000000000001
\titem 1 key (DEV_ITEMS DEV_ITEM 2) itemoff 16087 itemsize 98
\t\tdevid 2 total_bytes 30752636928 bytes_used 2181038080
\t\tuuid 22222222-aaaa-4bbb-8ccc-000000000002
\titem 2 key (FIRST_CHUNK_TREE CHUNK_ITEM 22020096) itemoff 15981 itemsize 80
\t\tlength 1073741824 owner 2 stripe_len 65536 type DATA|RAID1
\t\tnum_stripes 2 sub_stripes 1
\t\t\tstripe 0 devid 1 offset 2185232384
\t\t\tstripe 1 devid 2 offset 1048576
\titem 3 key (FIRST_CHUNK_TREE CHUNK_ITEM 1095761920) itemoff 15845 itemsize 112
\t\tlength 268435456 owner 2 stripe_len 65536 type METADATA|RAID1C3
\t\t\tstripe 0 devid 1 offset 1
\t\t\tstripe 1 devid 2 offset 2
\t\t\tstripe 2 devid 3 offset 3
\titem 4 key (FIRST_CHUNK_TREE CHUNK_ITEM 1364197376) itemoff 15765 itemsize 80
\t\tlength 1073741824 owner 2 stripe_len 65536 type DATA|RAID1
\t\t\tstripe 0 devid 3 offset 1
\t\t\tstripe 1 devid 1 offset 2
"""

DETAIL = """/dev/md127:
           Version : 1.2
     Creation Time : Mon Dec  7 10:00:00 2026
        Raid Level : raid5
        Array Size : 20953088 (19.98 GiB 21.46 GB)
      Raid Devices : 3
     Total Devices : 2
             State : clean, degraded
              Name : any:mypool
              UUID : 3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708
            Events : 42

    Number   Major   Minor   RaidDevice State
       0       8       48        0      active sync   /dev/sdd
       -       0        0        1      removed
       3       8       80        2      active sync   /dev/sdf
"""

EXAMINE = """/dev/sdd:
          Magic : a92b4efc
     Array UUID : 3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708
           Name : any:mypool
     Raid Level : raid5
   Raid Devices : 3
 Avail Dev Size : 20953088 sectors (9.99 GiB 10.73 GB)
    Device UUID : 0011aabb:ccdd0011:22334455:66778899
   Device Role : Active device 0
         Events : 42
"""


class Btrfs(unittest.TestCase):
    def test_parse_show(self):
        pools = btrfs.parse_show(SHOW)
        self.assertEqual(len(pools), 2)
        p = pools[0]
        self.assertEqual((p["label"], p["total_devices"], len(p["devices"])), ("usbpool", 3, 3))
        self.assertEqual(p["devices"][1], {"slot": 2, "size": 30752636928, "used": 2181038080,
                                           "path": "/dev/sde", "missing": False})
        self.assertFalse(p["some_missing"])
        self.assertTrue(pools[1]["some_missing"])
        self.assertEqual(pools[1]["label"], "")

    def test_chunk_tree(self):
        lay = btrfs.parse_chunk_tree(CHUNKS)
        self.assertEqual(lay["dev_uuids"], {"1": "11111111-aaaa-4bbb-8ccc-000000000001",
                                            "2": "22222222-aaaa-4bbb-8ccc-000000000002"})
        self.assertEqual(lay["profiles"], {"data": ["raid1"], "metadata": ["raid1c3"]})
        sets = {tuple(s["slots"]): s for s in lay["sets"]}
        self.assertEqual(sets[(1, 2)]["data"], 1 << 30)
        self.assertEqual(sets[(1, 3)]["data"], 1 << 30)
        self.assertEqual(sets[(1, 2, 3)]["metadata"], 256 << 20)
        self.assertEqual(lay["per_dev"]["1"]["data"], 2 << 30)


class Mdadm(unittest.TestCase):
    def test_uuid_forms(self):
        d = mdadm.dashed("3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708")
        self.assertEqual(d, "3f2a1b4c-5d6e-7f80-91a2-b3c4d5e6f708")
        self.assertEqual(mdadm.colon(d), "3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708")

    def test_parse_detail(self):
        r = mdadm.parse_detail(DETAIL)
        self.assertEqual((r["level"], r["raid_devices"], r["name"]), ("raid5", 3, "any:mypool"))
        self.assertIn("degraded", r["state"])
        self.assertEqual([(m["slot"], m["path"]) for m in r["members"]], [(0, "/dev/sdd"), (1, None), (2, "/dev/sdf")])
        self.assertEqual(r["members"][1]["state"], "removed")

    def test_parse_examine(self):
        r = mdadm.parse_examine(EXAMINE)
        self.assertEqual(r["uuid"], "3f2a1b4c-5d6e-7f80-91a2-b3c4d5e6f708")
        self.assertEqual(r["dev_uuid"], "0011aabb-ccdd-0011-2233-445566778899")
        self.assertEqual((r["raid_devices"], r["role"]), (3, "Active device 0"))


class Busy(unittest.TestCase):
    POOL = {"fs_uuid": "aaaabbbb-0000-4cf6-ba34-000000000001", "mounted_at": "/mnt/p", "md_dev": "/dev/md127"}

    def sysfs(self, value):
        return mock.patch("builtins.open", mock.mock_open(read_data=value + "\n"))

    def test_btrfs_exclusive_op_refused(self):
        with self.sysfs("balance"), self.assertRaises(common.Abort) as e:
            btrfs.require_idle(self.POOL)
        self.assertIn("rebalance is still running", str(e.exception))

    def test_btrfs_paused_balance_refused(self):
        with self.sysfs("none"), mock.patch.object(btrfs, "capture", return_value=(0, "Balance on '/mnt/p' is paused", "")), \
                self.assertRaises(common.Abort):
            btrfs.require_idle(self.POOL)

    def test_btrfs_idle(self):
        with self.sysfs("none"), mock.patch.object(btrfs, "capture", return_value=(0, "No balance found on '/mnt/p'", "")):
            btrfs.require_idle(self.POOL)

    def test_mdadm(self):
        for action, refused in (("idle", False), ("check", False), ("recover", True), ("reshape", True)):
            with self.sysfs(action):
                if refused:
                    with self.assertRaises(common.Abort):
                        mdadm.require_idle(self.POOL)
                else:
                    mdadm.require_idle(self.POOL)


class MdadmReplace(unittest.TestCase):
    def pool(self, state):
        return {"md_dev": "/dev/md127", "devices": [
            {"slot": 0, "path": "/dev/sdd", "state": "active sync", "missing": False},
            {"slot": 1, "path": "/dev/sde", "state": state, "missing": False}]}

    def calls(self, state, old="/dev/sde"):
        with mock.patch.object(mdadm, "require_running", return_value="/dev/md127"), \
                mock.patch.object(mdadm, "run") as run:
            mdadm.replace({}, self.pool(state), old, {"path": "/dev/sdx"})
        return [c.args[2:] for c in run.call_args_list]

    def test_healthy_member_is_copied_live(self):
        self.assertEqual(self.calls("active sync"), [("--add-spare", "/dev/sdx"), ("--replace", "/dev/sde", "--with", "/dev/sdx")])

    def test_failed_member_is_removed_then_rebuilt(self):
        self.assertEqual(self.calls("faulty"), [("--fail", "/dev/sde"), ("--remove", "/dev/sde"), ("--add", "/dev/sdx")])

    def test_unknown_member_refused(self):
        with self.assertRaises(common.Abort):
            self.calls("active sync", old="/dev/sdq")


class Udev(unittest.TestCase):
    PID = "aaaabbbb-0000-4cf6-ba34-000000000001"
    SUB = "11111111-aaaa-4bbb-8ccc-000000000001"

    def test_btrfs_rule(self):
        t = udev.btrfs_rule(self.PID, "usbpool", self.SUB)
        self.assertIn(f'ENV{{ID_FS_UUID_SUB}}=="{self.SUB}"', t)
        self.assertIn('ENV{UDISKS_NAME}="usbpool"', t)

    def test_rejects_injection(self):
        with self.assertRaises(common.Abort):
            udev.btrfs_rule(self.PID, "x", 'abc", RUN+="/bin/sh')
        with self.assertRaises(common.Abort):
            udev.btrfs_rule('x", RUN+="evil', "x", self.SUB)
        # unsafe labels are replaced, not embedded
        t = udev.btrfs_rule(self.PID, 'a"; RUN+="x', self.SUB)
        self.assertNotIn("RUN", t)

    def test_mdadm_rule(self):
        t = udev.mdadm_rule("3f2a1b4c-5d6e-7f80-91a2-b3c4d5e6f708", "raid", "3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708")
        self.assertIn('ENV{MD_UUID}=="3f2a1b4c:5d6e7f80:91a2b3c4:d5e6f708"', t)
        self.assertIn("linux_raid_member", t)


class Labels(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(common.check_label("pool_1"), "pool_1")
        common.check_label("a" * 16, "ext4")
        for bad, fs in (("a" * 13, "xfs"), ("a" * 17, "ext4"), ("bad name", None), ("", None), ("x/y", None)):
            with self.assertRaises(common.Abort):
                common.check_label(bad, fs)


class Fstab(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "fstab")
        with open(self.path, "w") as f:
            f.write("UUID=root / btrfs defaults 0 0\n")
        self.patches = [mock.patch.object(fstab, "FSTAB", self.path),
                        mock.patch.object(fstab, "capture", lambda *a, **k: (0, self.verify(), "")),
                        mock.patch.object(fstab.os, "makedirs"),
                        mock.patch.object(fstab, "run", return_value=0)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def read(self):
        with open(self.path) as f:
            return f.read()

    bad = ()        # sources `findmnt --verify` cannot reach

    def verify(self):
        """Imitates `findmnt --verify` (util-linux 2.42)."""
        out, errors = "", 0
        for line in self.read().splitlines():
            f = line.split()
            if len(f) < 2 or f[0].startswith("#"):
                continue
            if f[0] in self.bad:
                errors += 1
                out += f"{f[1]}\n   [E] unreachable on boot required source: {f[0]}\n"
        return out + f"\n0 parse errors, {errors} error{'s' if errors != 1 else ''}, 0 warnings\n"

    def test_unplugged_other_pool_does_not_block_changes(self):
        fstab.add("UUID=other", "/mnt/other", "btrfs", "noatime", "other")
        self.bad = ("UUID=other",)
        fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime", "pool")
        self.assertIn("UUID=abc", self.read())
        fstab.remove("UUID=abc")
        self.assertNotIn("UUID=abc", self.read())
        self.assertIn("UUID=other", self.read())

    def test_new_error_restores_the_backup(self):
        before = self.read()
        self.bad = ("UUID=root", "UUID=abc")
        with self.assertRaises(common.Abort) as e:
            fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime", "pool")
        self.assertIn("/mnt/pool [E] unreachable on boot required source: UUID=abc", str(e.exception))
        self.assertNotIn("UUID=root", str(e.exception))
        self.assertEqual(self.read(), before)

    def test_creates_the_mount_folder(self):
        fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime", "pool")
        fstab.os.makedirs.assert_called_once_with("/mnt/pool", exist_ok=True)

    def test_quoted_entry_is_recognised(self):
        with open(self.path, "a") as f:
            f.write('UUID="abc" /mnt/pool btrfs nofail 0 0\n')
        self.assertEqual(fstab.target("UUID=abc"), "/mnt/pool")
        fstab.remove("UUID=abc")
        self.assertNotIn("abc", self.read())

    def test_add_remove(self):
        fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime,compress=zstd:1", "pool", 30)
        t = self.read()
        self.assertIn("UUID=abc  /mnt/pool  btrfs  noatime,compress=zstd:1,nofail,x-systemd.device-timeout=30s", t)
        self.assertIn("# usbpool pool 'pool'", t)
        fstab.remove("UUID=abc")
        t = self.read()
        self.assertNotIn("UUID=abc", t)
        self.assertNotIn("usbpool", t)
        self.assertIn("UUID=root", t)

    def test_add_options(self):
        with open(self.path, "a") as f:
            f.write("# usbpool pool 'pool'\nUUID=abc  /mnt/pool  btrfs  noatime,nofail,x-systemd.device-timeout=10s  0  0\n"
                    "UUID=abcd /mnt/x btrfs noatime 0 0\n")
        before = self.read()
        fstab.add_options("UUID=abc", ["nosuid", "nodev"])
        self.assertEqual(self.read(), before.replace("timeout=10s", "timeout=10s,nosuid,nodev"))
        backups = self.backups()
        fstab.add_options("UUID=abc", ["nosuid", "nodev"])                      # nothing left to do
        fstab.add_options("UUID=none", ["nosuid", "nodev"])
        self.assertEqual(self.backups(), backups)
        with open(self.path, "w") as f:
            f.write("UUID=abc /mnt/pool btrfs noatime,suid\n")                   # turned off on purpose
        fstab.add_options("UUID=abc", ["nosuid", "nodev"])
        self.assertEqual(self.read(), "UUID=abc /mnt/pool btrfs noatime,suid,nodev\n")

    def backups(self):
        return sorted(n for n in os.listdir(self.dir.name) if ".bak-" in n)

    def test_old_backups_are_deleted(self):
        first = "fstab.bak-usbpool-20261207-100000"
        other = ["fstab.bak-mine", "fstab.bak-usbpool-20261207-100000.txt"]
        for n in [first, *other] + [f"fstab.bak-usbpool-20261208-10000{i}" for i in range(8)]:
            with open(os.path.join(self.dir.name, n), "w") as f:
                f.write(n)
        fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime", "pool")
        left = self.backups()
        self.assertEqual([n for n in left if n in other], other)
        ours = [n for n in left if n not in other]
        self.assertEqual(len(ours), 1 + fstab.KEEP_BACKUPS)
        self.assertEqual(ours[:2], [first, "fstab.bak-usbpool-20261208-100005"])
        with open(os.path.join(self.dir.name, ours[-1])) as f:                  # the one made just now
            self.assertEqual(f.read(), "UUID=root / btrfs defaults 0 0\n")

    def test_rejects_bad_options(self):
        with self.assertRaises(common.Abort):
            fstab.add("UUID=abc", "/mnt/pool x", "btrfs", "noatime", "pool")
        with self.assertRaises(common.Abort):
            fstab.add("UUID=abc", "/mnt/pool", "btrfs", "noatime\nUUID=evil", "pool")


if __name__ == "__main__":
    unittest.main()
