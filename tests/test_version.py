# SPDX-License-Identifier: GPL-3.0-or-later
"""The version in the code and the changelog must be changed together. CI also compares it with release tags."""
import os
import re
import unittest

from tests import _paths
from usbpool import config


class Version(unittest.TestCase):
    def test_newest_changelog_entry_is_this_version(self):
        with open(os.path.join(_paths.ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            released = re.findall(r"^## (\d+\.\d+\.\d+) ", f.read(), re.M)      # skips "## Unreleased"
        self.assertEqual(released[0], config.VERSION)


if __name__ == "__main__":
    unittest.main()
