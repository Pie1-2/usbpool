# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from tests import _paths  # noqa: F401
from usbpool import backends

G = backends.GIB


class Capacity(unittest.TestCase):
    def test_btrfs_raid1_equal(self):
        self.assertEqual(backends.usable("btrfs", "raid1", [30 * G] * 3), 45 * G)

    def test_btrfs_raid1_one_big_drive(self):
        # the big drive can only pair with the others: usable = sum of the small ones
        self.assertEqual(backends.usable("btrfs", "raid1", [10 * G, 10 * G, 100 * G]), 20 * G)

    def test_btrfs_raid1c3(self):
        self.assertEqual(backends.usable("btrfs", "raid1c3", [30 * G] * 3), 30 * G)

    def test_btrfs_single_and_raid0(self):
        self.assertEqual(backends.usable("btrfs", "single", [10 * G, 20 * G]), 30 * G)
        self.assertEqual(backends.usable("btrfs", "raid0", [10 * G, 10 * G]), 20 * G)

    def test_btrfs_raid5(self):
        self.assertEqual(backends.usable("btrfs", "raid5", [10 * G] * 4), 30 * G)

    def test_btrfs_raid10(self):
        self.assertEqual(backends.usable("btrfs", "raid10", [10 * G] * 4), 20 * G)

    def test_mdadm_levels(self):
        sizes = [10 * G, 10 * G, 12 * G, 10 * G]
        self.assertEqual(backends.usable("mdadm", "raid1", sizes), 10 * G)
        self.assertEqual(backends.usable("mdadm", "raid5", sizes), 30 * G)
        self.assertEqual(backends.usable("mdadm", "raid6", sizes), 20 * G)
        self.assertEqual(backends.usable("mdadm", "raid10", sizes), 20 * G)

    def test_mdadm_too_few(self):
        self.assertEqual(backends.usable("mdadm", "raid6", [10 * G] * 3), 0)

    def test_mixed_warning(self):
        self.assertIsNone(backends.mixed_sizes_warning("mdadm", [10 * G, 10 * G]))
        self.assertIn("unused", backends.mixed_sizes_warning("mdadm", [10 * G, 20 * G]))
        self.assertIsNone(backends.mixed_sizes_warning("btrfs", [10 * G, 20 * G]))


class Levels(unittest.TestCase):
    def test_failures(self):
        self.assertEqual(backends.failures_survived("mdadm", "raid1", 3), 2)
        self.assertEqual(backends.failures_survived("btrfs", "raid1", 3), 1)
        self.assertEqual(backends.failures_survived("btrfs", "raid1c3", 3), 2)
        self.assertEqual(backends.failures_survived("btrfs", "raid0", 3), 0)

    def test_metadata_choice(self):
        self.assertEqual(backends.btrfs_metadata_for("raid1", 2), "raid1")
        self.assertEqual(backends.btrfs_metadata_for("raid1", 3), "raid1c3")
        self.assertEqual(backends.btrfs_metadata_for("single", 2), "raid1")
        self.assertEqual(backends.btrfs_metadata_for("raid1c3", 5), "raid1c3")
        self.assertEqual(backends.btrfs_metadata_for("raid1c4", 5), "raid1c4")
        self.assertEqual(backends.btrfs_metadata_for("raid6", 4), "raid1c3")

    def test_diagram_parity_rotates(self):
        grid = backends.diagram("mdadm", "raid5", 3)
        cols = [next(c for c, (_, k) in enumerate(row) if k == "parity") for row in grid]
        self.assertEqual(len(set(cols)), 3)
        for row in backends.diagram("mdadm", "raid6", 4):
            self.assertEqual(sum(1 for _, k in row if k == "parity"), 2)

    def test_diagram_mirror_copies_on_different_drives(self):
        for n in (2, 3, 4, 5):
            for level in ("raid1", "raid1c3"):
                grid = backends.diagram("btrfs", level, n)
                for c in range(n):      # a drive never holds two copies of the same chunk
                    labels = [row[c][0] for row in grid if row[c][1] != "empty"]
                    self.assertEqual(len(labels), len(set(labels)))


if __name__ == "__main__":
    unittest.main()
