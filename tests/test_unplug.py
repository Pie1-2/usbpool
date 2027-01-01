# SPDX-License-Identifier: GPL-3.0-or-later
"""Drives unplugged while a pool is mounted, running operations, and the advice the GUI gives about them."""
import contextlib
import io
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from tests import _paths  # noqa: F401
from usbpool import app, model, store, system
from usbpool_root import btrfs, common, mounts, pools

PID = "30462a41-7f1a-4539-b2c7-14369e792ae8"
OTHER = "3ac2a18e-f1c5-4bcc-bae3-4cf6507e20a1"
CONF = {**common.DEFAULTS, "PROTECTED_SET": set()}


def findmnt(*rows):
    return json.dumps({"filesystems": [{"target": t, "uuid": u, "fstype": f} for t, u, f in rows]})


# ----------------------------------------------------------------------------- root helper

class StaleMountLookup(unittest.TestCase):
    """findmnt shows no UUID for a btrfs whose drives are all gone ("<missing disk>")."""

    def table(self, fsid=None, sysfs=()):
        out = findmnt(("/", OTHER, "btrfs"), ("/dev", None, "devtmpfs"), ("/mnt/TestPool2", None, "btrfs"))
        with mock.patch.object(mounts, "capture", return_value=(0, out, "")), \
                mock.patch.object(mounts, "btrfs_fsid", return_value=fsid), \
                mock.patch.object(mounts, "mounted_btrfs_ids", return_value=set(sysfs)):
            return mounts.mount_table()

    def test_asks_the_filesystem(self):
        self.assertIn(("/mnt/TestPool2", PID), self.table(fsid=PID))

    def test_only_unaccounted_btrfs(self):
        self.assertIn(("/mnt/TestPool2", PID), self.table(sysfs={OTHER, PID}))

    def test_two_unaccounted_stay_unknown(self):
        t = self.table(sysfs={OTHER, PID, "aaaaaaaa-0000-0000-0000-000000000000"})
        self.assertIn(("/mnt/TestPool2", None), t)
        self.assertIn(("/dev", None), t)                 # never guessed for other filesystems

    def test_gui_uses_the_same_logic(self):
        out = findmnt(("/", OTHER, "btrfs"), ("/mnt/TestPool2", None, "btrfs"))
        with mock.patch.object(system, "run", return_value=(0, out, "")), \
                mock.patch.object(system, "btrfs_fsid", return_value=None), \
                mock.patch.object(system, "mounted_btrfs_ids", return_value={OTHER, PID}):
            self.assertEqual(system.mounted_target(PID), "/mnt/TestPool2")

    def test_real_root_filesystem(self):
        if not os.path.isdir("/sys/fs/btrfs") or system.btrfs_fsid("/") is None:
            self.skipTest("/ is not btrfs")
        self.assertIn(system.btrfs_fsid("/"), system.mounted_btrfs_ids())


class Unmount(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.results = []
        for target, name, new in ((mounts, "capture", self.capture), (mounts.time, "sleep", lambda s: None),
                                  (mounts, "mount_users", lambda mnt: ["dolphin (pid 42)"])):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def capture(self, *args, **_):
        self.calls.append(args)
        return self.results.pop(0) if self.results else (0, "", "")

    def test_waits_while_busy(self):
        self.results = [(32, "", "umount: /mnt/p: target is busy.")] * 2
        mounts.umount("/mnt/p")
        self.assertEqual(len(self.calls), 3)

    def test_names_who_keeps_it_busy(self):
        self.results = [(32, "", "umount: /mnt/p: target is busy.")] * 5
        with self.assertRaises(common.Abort) as e:
            mounts.umount("/mnt/p")
        self.assertIn("in use by dolphin (pid 42)", str(e.exception))
        self.assertEqual(len(self.calls), 5)

    def test_other_errors_are_not_retried(self):
        self.results = [(1, "", "umount: /mnt/p: not mounted.")]
        with mock.patch.object(mounts, "mount_users", return_value=[]), self.assertRaises(common.Abort) as e:
            mounts.umount("/mnt/p")
        self.assertIn("not mounted", str(e.exception))
        self.assertEqual(len(self.calls), 1)


class MountUsers(unittest.TestCase):
    def test_cwd_and_open_files(self):
        with tempfile.TemporaryDirectory() as proc:
            def fake(pid, comm, cwd, fds=()):
                os.makedirs(os.path.join(proc, pid, "fd"))
                with open(os.path.join(proc, pid, "comm"), "w") as f:
                    f.write(comm + "\n")
                os.symlink(cwd, os.path.join(proc, pid, "cwd"))
                os.symlink("/", os.path.join(proc, pid, "root"))
                for i, target in enumerate(fds):
                    os.symlink(target, os.path.join(proc, pid, "fd", str(i)))
            fake("10", "bash", "/mnt/pool/photos")
            fake("11", "btrfs", "/", ["/dev/null", "/mnt/pool"])
            fake("12", "vim", "/home/k", ["/mnt/pool2/x"])       # a different folder with the same start
            os.makedirs(os.path.join(proc, "self"))
            self.assertEqual(mounts.mount_users("/mnt/pool", proc=proc), ["bash (pid 10)", "btrfs (pid 11)"])


class StopActivity(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.pool = {"id": PID, "fs_uuid": PID, "mounted_at": "/mnt/p", "devices": []}
        for name, new in (("run", lambda *a, **k: self.commands.append(a) or 0),):
            p = mock.patch.object(btrfs, name, new)
            p.start()
            self.addCleanup(p.stop)
        out = contextlib.redirect_stdout(io.StringIO())
        self.out = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def stop(self, op=None, scrub="finished"):
        def capture(*args, **_):
            if args == ("btrfs", "scrub", "cancel", "/mnt/p"):
                self.cancels += 1
                return (0, "scrub cancelled", "") if scrub == "running" else (2, "", "ERROR: scrub cancel failed: not running")
            return 0, "no stats available", ""          # btrfs-progs 6.6 right after a scrub was started
        self.cancels = 0
        with mock.patch.object(btrfs, "busy", return_value=op), mock.patch.object(btrfs, "capture", capture):
            btrfs.stop_activity(self.pool)

    def test_scrub_is_stopped(self):
        self.stop(scrub="running")
        self.assertEqual(self.cancels, 1)
        self.assertIn("Stopped the running scrub", self.out.getvalue())

    def test_rebalance_is_paused(self):
        self.stop(op="balance")
        self.assertEqual(self.commands, [("btrfs", "balance", "pause", "/mnt/p")])

    def test_nothing_running(self):
        self.stop(op="balance paused")
        self.assertEqual(self.commands, [])
        self.assertNotIn("scrub", self.out.getvalue())

    def test_replacement_must_finish(self):
        with self.assertRaises(common.Abort) as e:
            self.stop(op="device replace", scrub="running")
        self.assertIn("wait for it to finish", str(e.exception))
        self.assertEqual((self.commands, self.cancels), ([], 0))

    def test_mount_forgets_old_drive_names_first(self):
        self.pool["mounted_at"] = None
        self.pool["mountpoint"] = "/mnt/p"
        with mock.patch.object(mounts, "mount", lambda *a, **k: self.commands.append(("mount",) + a)), \
                mock.patch.object(btrfs.devices, "nodes_with", return_value=[]):
            btrfs.mount(CONF, self.pool)
        self.assertEqual([c[:4] for c in self.commands],
                         [("btrfs", "device", "scan", "--forget"), ("btrfs", "device", "scan"),
                          ("mount", f"UUID={PID}", "/mnt/p", "btrfs")])


class FindStale(unittest.TestCase):
    def find(self, devices, **kw):
        pool = {"id": PID, "fs_uuid": PID, "label": "p", "mounted_at": "/mnt/p", "devices": devices}
        with mock.patch.object(pools.btrfs, "find", return_value=pool), \
                mock.patch.object(pools.devices, "disk_of", return_value={"path": "/dev/nvme0n1", "tran": "nvme"}), \
                mock.patch.object(pools.devices, "pool_drive_problem", return_value="not a USB drive"):
            return pools.find(PID, CONF, **kw)

    def test_all_drives_gone(self):
        gone = [{"slot": i, "path": None, "missing": True} for i in (1, 2, 3)]
        self.assertTrue(pools.stale({"mounted_at": "/mnt/p", "devices": gone}))
        with self.assertRaises(common.Abort):
            self.find(gone)
        mod, pool = self.find(gone, allow_stale=True)
        self.assertIs(mod, pools.btrfs)

    def test_a_connected_drive_is_still_checked(self):
        devs = [{"slot": 1, "path": "/dev/nvme0n1p3", "missing": False}, {"slot": 2, "path": None, "missing": True}]
        self.assertFalse(pools.stale({"mounted_at": "/mnt/p", "devices": devs}))
        with self.assertRaises(common.Abort) as e:
            self.find(devs, allow_stale=True)
        self.assertIn("not a USB drive", str(e.exception))


# ----------------------------------------------------------------------------- GUI model

def lsblk_disk(name, uuid=PID, serial=None):
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "tran": "usb", "size": 1 << 34,
            "fstype": "btrfs", "uuid": uuid, "mountpoints": [None], "serial": serial}


class Build(unittest.TestCase):
    """A three-stick RAID1 btrfs pool, mounted at /mnt/TestPool2."""
    SUBS = {1: "sub-pink", 2: "sub-blue", 3: "sub-green"}

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = store.Store(os.path.join(d.name, "config.json"))
        self.store.add_pool(PID, "btrfs", "TestPool2")
        self.udev = {}
        for target, name, new in ((system, "udev_props", lambda p, **k: self.udev.get(p, {})),
                                  (system, "usb_info", lambda dev: {}), (system, "mount_source", lambda m: None),
                                  (system, "fstab_has", lambda u: None), (system, "read", lambda *a: None)):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.sync = mock.patch.object(store.Store, "sync_file", return_value=True).start()
        self.addCleanup(mock.patch.stopall)

    def build(self, missing=(), plugged=(), errors=None, scrub=None, mounted=True, subs_known=True, events=(),
              serials=None, old=(), sizes=None, options=""):
        present = [s for s in (1, 2, 3) if s not in missing]
        local = {"mounted": mounted, "mnt": "/mnt/TestPool2" if mounted else None, "fs_uuid": PID,
                 "degraded_mount": bool(missing), "usage": {}, "profiles": {}, "open": mounted, "options": options,
                 "devinfo": {s: {"errors": (errors or {}).get(s, {}), "missing": s in missing} for s in (1, 2, 3)}}
        devs = [{"slot": s, "size": 1 << 34, "missing": s in missing,
                 "path": None if s in missing else f"/dev/sd{'xyz'[s - 1]}",
                 "sub": self.SUBS[s] if subs_known or s not in missing else None} for s in (1, 2, 3)]
        status = {"found": True, "total_devices": 3, "devices": devs,
                  "check": {"fields": scrub or {}, "never": not scrub, "raw": ""},
                  "leftovers": [{"path": f"/dev/sd{'ghi'[s - 1]}", "disk": f"/dev/sd{'ghi'[s - 1]}", "seq": "9",
                                 "slot": s} for s in old]}
        blk = ([lsblk_disk(f"sd{'xyz'[s - 1]}", serial=(serials or {}).get(s)) for s in present]
               + [lsblk_disk(f"sd{'ghi'[s - 1]}") for s in plugged])
        for s in plugged:
            self.udev[f"/dev/sd{'ghi'[s - 1]}"] = {"ID_FS_UUID_SUB": self.SUBS[s]}
        for d in blk:
            d["size"] = (sizes or {}).get(d["name"], d["size"])
        detected = system.detect_pools(blk)
        return model.build(PID, self.store, local, status, list(events), blk, detected, True)

    @staticmethod
    def actions(pool):
        return [a for _, _, a in pool["issues"] if a]

    def test_missing_drive_not_back(self):
        pool = self.build(missing=[1])
        self.assertIn("1 drive is missing", " ".join(t for _, t, _ in pool["issues"]))
        self.assertNotIn(("Remount", "remount"), self.actions(pool))

    def test_drive_plugged_in_again(self):
        pool = self.build(missing=[1], plugged=[1])
        pink = pool["members"][0]
        self.assertEqual(pink["back"], "/dev/sdg")
        self.assertIn("Plugged in again", pink["health_text"])
        self.assertIn(("Remount", "remount"), self.actions(pool))
        self.assertNotIn("missing or failed", " ".join(t for _, t, _ in pool["issues"]))

    def test_one_back_one_still_missing(self):
        pool = self.build(missing=[1, 2], plugged=[2])
        text = " ".join(t for _, t, _ in pool["issues"])
        self.assertIn("plugged in again", text)
        self.assertIn("1 drive is missing", text)

    def texts(self, pool):
        return " ".join(t for _, t, _ in pool["issues"])

    def test_old_drive(self):
        pool = self.build(plugged=[1], old=[1])
        self.assertIn(("Erase old drive…", "erase_old"), self.actions(pool))
        self.assertIn("(/dev/sdg) is an old drive of this pool", self.texts(pool))
        self.assertEqual((pool["state"], pool["n_present"], len(pool["members"])), (model.WARN, 3, 3))
        pool = self.build(plugged=[1, 2], old=[1, 2])
        self.assertIn(("Erase old drives…", "erase_old"), self.actions(pool))
        self.assertNotIn("old drive", self.texts(self.build(old=[1])))          # unplugged since the last status
        pool = self.build(missing=[2], plugged=[1], old=[1])                    # not mistaken for the missing one
        self.assertNotIn("plugged in again", self.texts(pool))
        self.assertIn("1 drive is missing", self.texts(pool))

    def test_larger_replacement(self):
        full = ("Use full size", "use_full_size")
        pool = self.build(sizes={"sdy": 1 << 35})
        self.assertIn(full, self.actions(pool))
        self.assertIn("Drive 2 is larger than what the pool uses of it. Using all of it makes room for about 8.0 GiB more",
                      self.texts(pool))
        self.assertNotIn(full, self.actions(self.build(sizes={"sdy": (1 << 34) + (1 << 20)})))     # a hair larger
        self.assertNotIn(full, self.actions(self.build(sizes={"sdy": 1 << 35}, mounted=False)))
        self.store.set_profiles(PID, {"data": "raid1c3", "metadata": "raid1c3"})
        self.assertNotIn(full, self.actions(self.build(sizes={"sdy": 1 << 35})))                   # of no use here

    def test_pools_from_before_nosuid(self):
        fix = ("Turn on protection", "secure")
        self.assertIn(fix, self.actions(self.build(options="rw,noatime")))
        self.assertNotIn(fix, self.actions(self.build(options="rw,nosuid,nodev,noatime")))
        self.assertNotIn(fix, self.actions(self.build(options="", mounted=False)))
        with mock.patch.object(system, "fstab_opts", return_value=["noatime", "nofail"]):
            self.assertIn(fix, self.actions(self.build(mounted=False)))
            with mock.patch.object(system, "read", lambda p, *a: "MOUNT_OPTS_BTRFS=suid,dev"):     # on purpose
                self.assertNotIn(fix, self.actions(self.build(mounted=False, options="rw")))

    def test_all_unplugged(self):
        pool = self.build(missing=[1, 2, 3])
        self.assertTrue(pool["stale"])
        self.assertEqual(pool["title"], "Drives unplugged")
        self.assertIn(("Unmount", "umount"), self.actions(pool))
        self.sync.assert_not_called()               # nothing is written to a pool with no drives
        pool = self.build(missing=[1, 2, 3], scrub={"Status": "running", "Scrub started": "x"})
        self.assertEqual((pool["activity"], pool["busy_text"]), (None, ""))     # it died with the drives

    def test_all_plugged_in_again_even_if_unknown(self):
        pool = self.build(missing=[1, 2, 3], plugged=[1, 2, 3], subs_known=False)
        self.assertIn(("Remount", "remount"), self.actions(pool))

    def test_running_scrub_is_shown(self):
        pool = self.build(scrub={"Status": "running", "Scrub started": "Sat Dec 19 01:03:36 2026",
                                 "Bytes scrubbed": "2.60GiB  (50.00%)", "Time left": "0:01:05"})
        self.assertEqual(pool["activity_kind"], "scrub")
        self.assertEqual(pool["busy_text"], "Scrub running · 50%")
        self.assertEqual(pool["check_text"], "Scrub running, started Sat Dec 19 01:03:36 2026.")
        self.assertTrue(pool["check_running"])

    def test_repaired_errors_are_not_alarming(self):
        pool = self.build(scrub={"Status": "finished", "Scrub started": "x", "Error summary": "csum=12",
                                 "Corrected": "12", "Uncorrectable": "0"})
        self.assertEqual([s for s, t, _ in pool["issues"] if "scrub" in t], [model.OFF])
        pool = self.build(scrub={"Status": "finished", "Scrub started": "y", "Error summary": "csum=12",
                                 "Corrected": "9", "Uncorrectable": "3"})
        self.assertIn(model.BAD, [s for s, t, _ in pool["issues"] if "could not repair" in t])

    def test_old_error_counts(self):
        errs = {1: {"write_errs": 90818, "read_errs": 90895}}
        clean = {"Status": "finished", "Scrub started": "Sat Dec 19 01:30:00 2026", "Error summary": "csum=5",
                 "Corrected": "5", "Uncorrectable": "0"}
        started = model.datetime(2026, 12, 19, 1, 30).timestamp()

        def advice(since=None, at_start=181713):
            meta = self.store.meta(PID)
            meta.pop("scrub_io", None)
            if since is not None:
                meta["scrub_io"] = {"since": since, "io": {"1": at_start, "2": 0, "3": 0}}
            pool = self.build(errors=errs, scrub=clean)
            return pool["members"][0]["health"], self.actions(pool)

        reset, scrub = ("Reset counters", "reset_stats"), ("Scrub now", "check")
        # counted before a scrub that usbpool started, which then finished cleanly: old
        health, actions = advice(since=started - 5)
        self.assertEqual(health, model.WARN)
        self.assertIn(reset, actions)
        # no record of the counts before the scrub: cannot tell
        self.assertIn(scrub, advice()[1])
        # the record is from after that scrub started: it proves nothing about it
        self.assertIn(scrub, advice(since=started + 3600)[1])
        # yesterday's case: the drive was pulled during the scrub, so it counted errors meanwhile
        health, actions = advice(since=started - 5, at_start=0)
        self.assertEqual(health, model.BAD)
        self.assertIn(scrub, actions)

    def test_scrub_start_notes_the_counts(self):
        pool = window_pool(type="btrfs", members=[
            {"slot": 1, "errors": {"write_errs": 7, "read_errs": 1}}, {"slot": 2, "errors": {}}])
        w = Window(pool)
        meta = w.meta
        w.admin = lambda args, desc, on_success=None: on_success("")
        w.confirm = lambda *a: True
        app.MainWindow.start_check(w, False)
        self.assertEqual(meta["scrub_io"]["io"], {"1": 8, "2": 0})
        self.assertEqual(w.pending[2], "scrub")

    def test_reset_counters_also_ends_old_kernel_messages(self):
        event = {"ts": "2026-12-19T01:48:41+01:00", "msg": "BTRFS error: bdev /dev/sdx errs: gen 6",
                 "devs": {"sdx"}, "ports": set(), "fsdev": set(), "sev": model.BAD, "earlier": False}
        pink = self.build(events=[event])["members"][0]
        self.assertEqual((pink["health"], pink["ev_bad"], pink["ev_since"]), (model.WARN, 1, "since boot"))
        self.store.meta(PID)["errors_reset"] = model.datetime.fromisoformat("2026-12-19T02:00:00+01:00").timestamp()
        pool = self.build(events=[event])
        pink = pool["members"][0]
        self.assertEqual((pink["health"], pink["ev_bad"], pink["ev_earlier"]), (model.OK, 0, 1))
        self.assertEqual(pink["ev_since"], "since the counters were reset")
        self.assertEqual(pool["events"], [event])                       # still listed
        event["ts"] = "2026-12-19T02:10:00+01:00"                       # a new one counts again
        self.assertEqual(self.build(events=[event])["members"][0]["ev_bad"], 1)

    def test_name_comes_back_by_serial(self):
        self.store.data["known_drives"] = {"SER1": {"name": "Pink", "color": "#e8559b"},
                                           "SER2": {"name": "Blue", "color": "#3b7ddd"}}
        pool = self.build(serials={1: "SER1", 2: "SER2", 3: "SER2"})
        self.assertEqual([m["name"] for m in pool["members"]], ["Pink", "Drive 2", "Drive 3"])  # 2 and 3 alike
        self.assertEqual(self.store.meta(PID)["members"]["sub-pink"]["name"], "Pink")             # kept from now on

    def test_busy_text(self):
        self.assertEqual(model.busy_text(None), "")
        self.assertEqual(model.busy_text(("Rebalance running: 3 out of about 9 chunks", 66.7, None)),
                         "Rebalance running · 67%")
        self.assertEqual(model.busy_text(("Running: device add", None, None)), "Running: device add")
        self.assertEqual(model.busy_text(("Starting the scrub…", None, None)), "Starting the scrub…")


class PoolFile(unittest.TestCase):
    """Drive names stored on the pool survive Forget and Import."""

    def test_import_keeps_the_names_on_the_pool(self):
        with tempfile.TemporaryDirectory() as d:
            mnt = os.path.join(d, "pool")
            os.mkdir(mnt)
            names = {"sub-pink": {"name": "Pink", "color": "#e8559b"}}
            with open(os.path.join(mnt, store.POOL_FILE), "w") as f:
                json.dump({"usbpool": 2, "type": "btrfs", "label": "p", "profiles": {"data": "raid1"},
                           "members": names, "slots": {"1": "sub-pink"}}, f)
            s = store.Store(os.path.join(d, "config.json"))
            s.add_pool(PID, "btrfs", "p")                   # imported again: nothing known locally
            s.remember(PID, "sub-blue", None, 2)            # the app notes the slots first (marks it changed)
            self.assertTrue(s.sync_file(PID, mnt))
            self.assertEqual(s.meta(PID)["members"], names)
            self.assertEqual(s.meta(PID)["slots"], {"1": "sub-pink", "2": "sub-blue"})
            with open(os.path.join(mnt, store.POOL_FILE)) as f:
                self.assertEqual(json.load(f)["members"], names)
            s.set_drive(PID, "sub-pink", None, "Rose", "#e8559b")     # a rename made here still wins
            s.sync_file(PID, mnt)
            with open(os.path.join(mnt, store.POOL_FILE)) as f:
                self.assertEqual(json.load(f)["members"]["sub-pink"]["name"], "Rose")


class InactiveArray(unittest.TestCase):
    """One drive of an mdadm pool is there: the array is assembled but does not run."""

    def test_its_drive_is_not_called_a_spare(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(system, "usb_info", lambda dev: {}), \
                mock.patch.object(system, "udev_props", lambda p, **k: {}), mock.patch.object(system, "read", lambda *a: None):
            s = store.Store(os.path.join(d, "config.json"))
            s.add_pool(PID, "mdadm", "p")
            local = {"mounted": False, "mnt": None, "fs_uuid": None, "degraded_mount": False, "usage": None, "open": True,
                     "array_state": "inactive", "members": {"sdx": {"state": "spare", "errors": 0, "slot": "none"}}}
            status = {"found": True, "total_devices": 2, "level": "raid1", "devices": [
                {"slot": 0, "path": None, "size": 0, "missing": True, "sub": None, "state": "missing"},
                {"slot": 1, "path": "/dev/sdx", "size": 1 << 34, "missing": False, "sub": "b", "state": "Active device 1"}]}
            blk = [{**lsblk_disk("sdx"), "fstype": "linux_raid_member"}]
            pool = model.build(PID, s, local, status, [], blk, system.detect_pools(blk), True)
        self.assertEqual([m["health_text"] for m in pool["members"]], ["Missing", "Present (not mounted)"])
        self.assertEqual(pool["title"], "Drives missing")
        self.assertIn(("Mount degraded", "mount_degraded"), [a for _, _, a in pool["issues"]])


# ----------------------------------------------------------------------------- main window logic

class Window(types.SimpleNamespace):
    """Just enough of MainWindow to call its methods without building the window."""

    def __init__(self, pool, answers=()):
        super().__init__(pid=PID, pool=pool, pending=None, quiet_end=None, asked=[], steps=None,
                         answers=list(answers), store=mock.Mock(), forgotten=False)
        self.store.label.return_value = "TestPool2"
        self.meta = {}
        self.store.meta.return_value = self.meta
        self.store.forget.side_effect = lambda pid: setattr(self, "forgotten", True)
        self.store.data = {"selected": None}

    def ask(self, title, text, *buttons):
        self.asked.append(text)
        return self.answers.pop(0)

    def confirm(self, title, text):
        return self.ask(title, text)

    def ask_three(self, title, text, yes, no):
        return self.ask(title, text)

    def run_steps(self, steps, on_done=None):
        self.steps = [a for a, _ in steps]
        if on_done:
            on_done()

    def ok_to_stop(self, action):
        return app.MainWindow.ok_to_stop(self, action)

    def expect(self, *args):
        return app.MainWindow.expect(self, *args)

    def log_line(self, text):
        pass

    def select_pool(self, pid):
        pass


def window_pool(**kw):
    return {"id": PID, "label": "TestPool2", "mounted": True, "mnt": "/mnt/TestPool2", "fstab": None,
            "activity": None, "activity_kind": None, "md_open": None, "members": [], **kw}


class WindowLogic(unittest.TestCase):
    def test_started_scrub_shows_at_once(self):
        w = Window(window_pool())
        app.MainWindow.expect(w, PID, "Starting the scrub…", "scrub")
        pool = window_pool(check_running=False)
        app.MainWindow.apply_pending(w, pool)
        self.assertEqual((pool["activity_kind"], pool["busy_text"], pool["check_running"]),
                         ("scrub", "Starting the scrub…", True))
        real = window_pool(activity=("Scrub running: 1%", 1.0, "check-cancel"), activity_kind="scrub")
        app.MainWindow.apply_pending(w, real)                         # the status has caught up
        self.assertIsNone(w.pending)
        self.assertEqual(real["activity"][0], "Scrub running: 1%")

    def test_unmount_during_scrub_asks_first(self):
        pool = window_pool(activity=("Scrub running: 2.6GiB (50%)", 50.0, "check-cancel"), activity_kind="scrub")
        w = Window(pool, answers=[False])
        self.assertFalse(app.MainWindow.ok_to_stop(w, "Unmount"))
        self.assertIn("It stops", w.asked[0])
        w = Window(pool, answers=[True])
        self.assertTrue(app.MainWindow.ok_to_stop(w, "Unmount"))
        self.assertEqual(w.quiet_end[0], PID)                         # no "has ended" message for this

    def test_replacement_blocks_unmount(self):
        w = Window(window_pool(activity=("Replacing a drive: 10% done", 10.0, None), activity_kind="replace"))
        with mock.patch.object(app.QMessageBox, "information") as info:
            self.assertFalse(app.MainWindow.ok_to_stop(w, "Eject"))
        info.assert_called_once()

    def test_forget_offers_to_unmount(self):
        w = Window(window_pool(fstab="/mnt/TestPool2"), answers=[True, True])
        app.MainWindow.forget_pool(w)
        self.assertIn("Unmount it too", w.asked[0])
        self.assertEqual(w.steps, [["umount", PID], ["fstab-remove", PID]])
        self.assertTrue(w.forgotten)

    def test_forget_only_keeps_it_mounted(self):
        w = Window(window_pool(), answers=[False])
        app.MainWindow.forget_pool(w)
        self.assertEqual(w.steps, [])
        self.assertTrue(w.forgotten)

    def test_forget_unmounted(self):
        w = Window(window_pool(mounted=False, mnt=None), answers=[False])
        app.MainWindow.forget_pool(w)
        self.assertFalse(w.forgotten)                                 # answered No

    def test_erase_old_drives(self):
        old = [{"disk": "/dev/sdg", "seq": "9", "title": "SanDisk (/dev/sdg)"}, {"disk": "/dev/sdh", "seq": None, "title": "B"}]
        w = Window(window_pool(old_drives=old), answers=[True])
        app.MainWindow.erase_old(w)
        self.assertIn("SanDisk (/dev/sdg)", w.asked[0])
        self.assertEqual(w.steps, [["erase-old", PID, "/dev/sdg@9"], ["erase-old", PID, "/dev/sdh"]])
        w = Window(window_pool(old_drives=old), answers=[False])
        app.MainWindow.erase_old(w)
        self.assertIsNone(w.steps)

    def test_remount_then_scrub(self):
        w = Window(window_pool(), answers=[True])
        app.MainWindow.remount(w)
        self.assertEqual(w.steps, [["umount", PID], ["mount", PID], ["check-start", PID]])
        self.assertEqual(w.pending[:3], (PID, "Starting the scrub…", "scrub"))
        self.assertIn("since", w.meta["scrub_io"])


if __name__ == "__main__":
    unittest.main()
