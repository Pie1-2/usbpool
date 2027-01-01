# SPDX-License-Identifier: GPL-3.0-or-later
"""The create wizard keeps its choices when the password prompt is cancelled. Needs a (virtual) screen for Qt."""
import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from tests import _paths  # noqa: E402,F401
from usbpool import app, dialogs, store, system  # noqa: E402

GIB = 1 << 30


def disk(name):
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "tran": "usb", "size": 16 * GIB, "serial": name,
            "model": "Stick", "vendor": "Test", "fstype": None, "uuid": None, "mountpoints": [None], "rm": True}


class CancelledPassword(unittest.TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, new in (("lsblk_all", lambda: [disk("sdy"), disk("sdz")]), ("udev_props", lambda p, **k: {}),
                          ("disk_seqs", lambda: {"sdy": "1", "sdz": "2"}), ("fstab_specs", set), ("have", lambda t: True),
                          ("load_sys_conf", lambda: {"PROTECTED_SET": set()})):
            p = mock.patch.object(system, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.store = store.Store(os.path.join(d.name, "config.json"))

    def test_everything_is_still_filled_in(self):
        seen, actions = [], []

        def fill_in(wiz):
            tree = wiz.p_drives.picker.tree
            for i in range(tree.topLevelItemCount()):
                tree.topLevelItem(i).setCheckState(0, app.Qt.CheckState.Checked)
            wiz.next()
            wiz.next()
            wiz.p_opts.name.setText("holiday")
            wiz.p_opts.fstab.setChecked(False)
            wiz.next()

        def user(wiz):              # what the user does each time the wizard opens
            seen.append((wiz.currentPage() is wiz.p_sum, wiz.label(), wiz.n(), wiz.p_sum.cancelled.isVisible()))
            if len(seen) == 1:
                fill_in(wiz)
                wiz.accept()
            else:
                actions.append(wiz.args())
                wiz.reject()

        window = types.SimpleNamespace(store=self.store, admin=mock.Mock())
        window.run_create_wizard = lambda w: app.MainWindow.run_create_wizard(window, w)
        wiz = dialogs.CreateWizard(None, self.store)
        QTimer.singleShot(0, lambda: user(wiz))
        window.run_create_wizard(wiz)
        args, kw = window.admin.call_args
        QTimer.singleShot(0, lambda: user(wiz))
        kw["on_cancel"]()
        self.assertEqual(seen[1], (True, "holiday", 2, True))           # on the last page, with a note
        self.assertEqual(actions, [args[0]])
        self.assertEqual(args[0], ["create", "btrfs", "holiday", "raid1", "raid1", "no", "/dev/sdy@1", "/dev/sdz@2"])
        self.assertEqual(wiz.result(), QDialog.DialogCode.Rejected)
        window.admin.assert_called_once()

    def test_only_a_refused_password_counts_as_cancelled(self):
        for code, called in ((126, 1), (127, 1), (2, 0), (0, 0)):
            cancel, window = mock.Mock(), mock.Mock(admin_out=["ERROR: x"])
            with mock.patch.object(app.QMessageBox, "warning"):
                app.MainWindow.admin_done(window, mock.Mock(), code, "Creating", None, cancel)
            self.qt.processEvents()
            self.assertEqual(cancel.call_count, called, code)


if __name__ == "__main__":
    unittest.main()
