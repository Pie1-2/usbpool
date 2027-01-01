# SPDX-License-Identifier: GPL-3.0-or-later
"""Main window."""
import html
import json
import os
import re
import sys
import time

from PySide6.QtCore import QProcess, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
    QStackedWidget, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import dialogs, help as glossary, model, system
from .config import ADMIN_HELPER, APP_NAME, STATUS_HELPER
from .model import BAD, OFF, OK, WARN
from .store import Store
from .widgets import (
    COLORS, SEV_COLOR, AddCard, CopyLayout, DriveCard, InfoButton, badge, bar, dot_icon, icon, set_badge, tip,
    with_info, wrap,
)


def destroy_result(out):
    """(warnings, drives that can be powered off) from the output of the helper's destroy command."""
    warnings, drives = [], []
    for line in out.splitlines():
        if line.startswith("WARNING: "):
            warnings.append(line[len("WARNING: "):])
        elif line.startswith("DRIVES="):
            drives = line[len("DRIVES="):].split()
    return warnings, drives


class MainWindow(QMainWindow):
    def __init__(self, store=None):
        super().__init__()
        self.store = store or Store()
        self.helpers_ok = os.path.exists(STATUS_HELPER) and os.path.exists(ADMIN_HELPER)
        self.pid = None
        self.L = None
        self.P = None
        self.blk = []
        self.detected = {}
        self.events = []
        self.events_sig = None
        self.cards = {}
        self.card_order = None
        self.card_type = None
        self.admin_proc = None
        self.admin_out = []
        self.status_proc = None
        self.journal_proc = None
        self.pool = None
        self.pending = None         # (pool id, text, kind, since): an operation just started, not yet in the status
        self.quiet_end = None       # (pool id, since): the user stopped the operation, so do not announce its end

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon("drive-multidisk", "drive-removable-media-usb"))
        self.resize(1360, 900)
        self.build_menu()
        self.build_ui()

        self.fast = QTimer(self, interval=3000, timeout=self.refresh_local)
        self.fast.start()
        self.priv_timer = QTimer(self, singleShot=True, timeout=self.refresh_priv)
        self.journal_timer = QTimer(self, interval=60000, timeout=self.refresh_journal)
        self.journal_timer.start()
        self.refresh_local()
        sel = self.store.data.get("selected")
        self.select_pool(sel if sel in self.store.pools() else next(iter(self.store.pools()), None))
        self.refresh_journal()

    # ------------------------------------------------------------------ layout
    def build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("&Pool")
        m.setToolTipsVisible(True)
        self.m_create = m.addAction(icon("list-add"), "&Create pool…", self.create_pool)
        self.m_import = m.addAction(icon("document-import"), "&Import pool…", self.import_pool)
        m.addSeparator()
        a = m.addAction(icon("view-refresh"), "&Refresh", self.refresh_all)
        a.setShortcut(QKeySequence.StandardKey.Refresh)
        m.addSeparator()
        a = m.addAction(icon("application-exit"), "&Quit", self.close)
        a.setShortcut(QKeySequence.StandardKey.Quit)
        h = mb.addMenu("&Help")
        h.setToolTipsVisible(True)
        a = h.addAction(icon("help-contents"), "&Glossary", lambda: dialogs.GlossaryDialog(self).exec())
        a.setShortcut(QKeySequence.StandardKey.HelpContents)
        a.setToolTip("Explanations of every term used in this program.")
        a = h.addAction(icon("edit-copy"), "Copy &diagnostics…", self.copy_diagnostics)
        a.setToolTip("Collect system information for a bug report (serials and UUIDs are hidden).")
        h.addAction(icon("tools-report-bug", "dialog-warning"), "&Report a bug…", dialogs.report_bug)
        h.addSeparator()
        h.addAction(icon("help-about"), f"&About {APP_NAME}", lambda: dialogs.about(self))

    def build_ui(self):
        root = QSplitter(Qt.Orientation.Horizontal)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 12, 4, 10)
        sl.addWidget(QLabel("<b>Pools</b>"))
        self.pool_list = QListWidget()
        self.pool_list.setIconSize(QSize(12, 12))
        self.pool_list.setSpacing(2)
        self.pool_list.currentItemChanged.connect(self.pool_clicked)
        sl.addWidget(self.pool_list, 1)
        self.b_create = tip(QPushButton(icon("list-add"), "Create pool…"),
                            "Combine two or more USB drives into a new pool. The drives are erased.")
        self.b_create.clicked.connect(self.create_pool)
        self.b_import = tip(QPushButton(icon("document-import"), "Import pool…"),
                            "Add a pool that already exists on plugged-in drives, e.g. from another computer. "
                            "Nothing is changed on the drives.")
        self.b_import.clicked.connect(self.import_pool)
        sl.addWidget(self.b_create)
        sl.addWidget(self.b_import)
        side.setMinimumWidth(210)
        root.addWidget(side)

        right = QSplitter(Qt.Orientation.Vertical)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.build_empty_page())
        self.stack.addWidget(self.build_pool_page())
        right.addWidget(self.stack)
        tabs = QTabWidget()
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setFont(QFont("monospace"))
        self.log.setMaximumBlockCount(5000)
        tabs.addTab(self.log, icon("utilities-terminal"), "Activity log")
        self.ev_tree = QTreeWidget()
        self.ev_tree.setHeaderLabels(["Time", "Drive", "Level", "Kernel message"])
        self.ev_tree.setRootIsDecorated(False)
        self.ev_tree.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        tabs.addTab(self.ev_tree, icon("dialog-information"), "Kernel events (7 days)")
        tabs.setTabToolTip(1, glossary.tooltip("kernel_log"))
        right.addWidget(tabs)
        right.setStretchFactor(0, 4)
        right.setStretchFactor(1, 1)
        right.setSizes([680, 180])
        root.addWidget(right)
        root.setStretchFactor(1, 1)
        root.setSizes([240, 1120])
        self.setCentralWidget(root)
        self.log_line(f"{APP_NAME} started.")
        if not self.helpers_ok:
            self.log_line("Helper tools not installed: run 'sudo ./install.sh' in the usbpool folder.")

    def build_empty_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addStretch()
        ic = QLabel()
        ic.setPixmap(icon("drive-multidisk", "drive-removable-media-usb").pixmap(64, 64))
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(ic)
        t = QLabel("<h2>No pools yet</h2>Combine USB sticks, SSDs or hard drives into one drive that keeps "
                   "working when a drive fails.<br>Create a pool from drives you can erase, or import one that "
                   "already exists on plugged-in drives.")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setWordWrap(True)
        v.addWidget(t)
        row = QHBoxLayout()
        row.addStretch()
        for text, name, slot in (("Create pool…", "list-add", self.create_pool),
                                 ("Import pool…", "document-import", self.import_pool),
                                 ("What is all this?", "help-contents", lambda: dialogs.GlossaryDialog(self).exec())):
            b = QPushButton(icon(name), text)
            b.setMinimumHeight(36)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        v.addStretch()
        return w

    def build_pool_page(self):
        top = QWidget()
        outer = QVBoxLayout(top)
        outer.setContentsMargins(12, 12, 16, 0)
        head = QHBoxLayout()
        self.head_icon = QLabel()
        self.head_icon.setPixmap(icon("drive-multidisk", "drive-removable-media-usb").pixmap(44, 44))
        head.addWidget(self.head_icon)
        tv = QVBoxLayout()
        self.title = QLabel()
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.7)
        f.setBold(True)
        self.title.setFont(f)
        self.subtitle = QLabel()
        self.subtitle.setStyleSheet("color: palette(placeholder-text);")
        self.subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tv.addWidget(self.title)
        tv.addWidget(self.subtitle)
        head.addLayout(tv)
        head.addStretch()
        self.state_badge = badge("…", OFF)
        f = self.state_badge.font()
        f.setPointSizeF(f.pointSizeF() * 1.2)
        self.state_badge.setFont(f)
        head.addWidget(self.state_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(InfoButton("health"), 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(head)

        acts = QHBoxLayout()
        self.b_mount = QPushButton()
        self.b_mount.clicked.connect(self.toggle_mount)
        self.b_degraded = tip(QPushButton(icon("dialog-warning"), "Mount degraded…"), "degraded")
        self.b_degraded.clicked.connect(self.mount_degraded)
        self.b_eject = tip(QPushButton(icon("media-eject"), "Eject"), "eject")
        self.b_eject.clicked.connect(self.eject)
        self.b_check = QPushButton(icon("tools-check-spelling", "dialog-ok"), "Scrub now")
        self.b_check.clicked.connect(lambda: self.start_check(False))
        self.b_maint = QPushButton(icon("configure", "view-sort"), "Maintenance")
        self.maint_menu = QMenu(self)
        self.maint_menu.setToolTipsVisible(True)
        self.b_maint.setMenu(self.maint_menu)
        self.b_more = QPushButton(icon("application-menu"), "More")
        self.more_menu = QMenu(self)
        self.more_menu.setToolTipsVisible(True)
        self.a_fstab = self.more_menu.addAction("Mount automatically at boot", self.toggle_fstab)
        self.a_fstab.setCheckable(True)
        self.a_fstab.setToolTip(glossary.tooltip("fstab"))
        self.a_merge = self.more_menu.addAction("Show as one drive in file managers", self.toggle_merge)
        self.a_merge.setCheckable(True)
        self.a_merge.setToolTip(glossary.tooltip("filemanager"))
        self.a_merge_fix = self.more_menu.addAction("Fix the file-manager entry", self.fix_merge)
        self.a_own = self.more_menu.addAction("Take ownership of the pool folder", self.take_ownership)
        self.a_own.setToolTip(glossary.tooltip("ownership"))
        self.a_open = self.more_menu.addAction(icon("folder-open"), "Open in file manager", self.open_folder)
        self.more_menu.addSeparator()
        self.a_forget = self.more_menu.addAction(icon("list-remove"), "Forget pool (keeps data)…", self.forget_pool)
        self.a_forget.setToolTip(glossary.tooltip("forget"))
        self.a_destroy = self.more_menu.addAction(icon("edit-delete"), "Destroy pool (erase drives)…", self.destroy_pool)
        self.a_destroy.setToolTip(glossary.tooltip("destroy"))
        self.b_more.setMenu(self.more_menu)
        self.b_add = tip(QPushButton(icon("list-add"), "Add drive…"), "add")
        self.b_add.clicked.connect(self.add_drive)
        for b in (self.b_mount, self.b_degraded, self.b_eject, self.b_check, self.b_maint, self.b_more):
            acts.addWidget(b)
        acts.addStretch()
        acts.addWidget(self.b_add)
        outer.addLayout(acts)

        ov = QFrame(objectName="overview")
        ov.setStyleSheet("#overview { border: 1px solid palette(mid); border-radius: 10px; background: palette(base); }")
        og = QGridLayout(ov)
        og.setContentsMargins(14, 12, 14, 12)
        self.cap_bar = bar(16)
        self.cap_lbl = QLabel()
        f = self.cap_lbl.font()
        f.setBold(True)
        self.cap_lbl.setFont(f)
        caprow = QHBoxLayout()
        caprow.addWidget(self.cap_lbl)
        caprow.addWidget(InfoButton("capacity"))
        caprow.addStretch()
        og.addLayout(caprow, 0, 0)
        og.addWidget(self.cap_bar, 1, 0)
        self.info_lbl = wrap("", "color: palette(placeholder-text);")
        og.addWidget(self.info_lbl, 2, 0)
        self.check_row = QHBoxLayout()
        self.check_lbl = wrap("")
        self.check_info = InfoButton("scrub")
        self.check_row.addWidget(self.check_lbl, 1)
        self.check_row.addWidget(self.check_info)
        og.addLayout(self.check_row, 3, 0)
        self.act_box = QFrame(objectName="activity")
        self.act_box.setStyleSheet("#activity { border-left: 4px solid #3b7ddd; border-radius: 4px; "
                                   "background: rgba(59,125,221,40); }")
        al = QHBoxLayout(self.act_box)
        al.setContentsMargins(8, 6, 8, 6)
        self.act_lbl = QLabel()
        self.act_lbl.setWordWrap(True)
        self.act_bar = bar()
        self.act_bar.setFixedWidth(240)
        self.act_cancel = QPushButton(icon("process-stop"), "Cancel")
        self.act_cancel.clicked.connect(self.cancel_activity)
        al.addWidget(QLabel("⏳"))
        al.addWidget(self.act_lbl, 1)
        al.addWidget(self.act_bar)
        al.addWidget(self.act_cancel)
        og.addWidget(self.act_box, 4, 0)
        self.act_box.hide()
        outer.addWidget(ov)
        self.copy_layout = CopyLayout()
        outer.addWidget(self.copy_layout)
        self.issues_box = QVBoxLayout()
        self.issues_box.setSpacing(4)
        outer.addLayout(self.issues_box)
        outer.addWidget(with_info("<b>Drives</b>", "drive.class", stretch=True))
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(12)
        self.add_card = AddCard()
        self.add_card.clicked.connect(self.add_drive)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.grid_host)
        outer.addWidget(scroll, 1)
        return top

    # ------------------------------------------------------------------ selection and refresh
    def pool_clicked(self, item, _prev=None):
        if item is not None:
            pid = item.data(Qt.ItemDataRole.UserRole)
            if pid != self.pid:
                self.select_pool(pid)

    def select_pool(self, pid):
        self.pid = pid
        self.store.data["selected"] = pid
        self.store.save()
        self.P = None
        self.pool = None
        self.events_sig = None
        for card in self.cards.values():
            card.hide()
            card.deleteLater()
        self.cards = {}
        self.card_order = None
        self.refresh_local()
        self.refresh_priv()

    def refresh_all(self):
        system.forget_udev_cache()
        self.refresh_local()
        self.refresh_priv()
        self.refresh_journal()

    def refresh_local(self):
        self.blk = system.lsblk_all()
        self.detected = system.detect_pools(self.blk)
        for pid, e in self.detected.items():
            multi = len(e["disks"]) > 1 or e["type"] == "mdadm"
            if multi and pid not in self.store.pools() and pid not in self.store.data["forgotten"]:
                self.store.add_pool(pid, e["type"], e["label"])
                self.log_line(f"Found {e['type']} pool “{e['label'] or pid[:8]}” on plugged-in drives and added it.")
                if self.pid is None:
                    self.pid = pid
                    self.store.data["selected"] = pid
                    QTimer.singleShot(0, self.refresh_priv)
        self.L = model.gather_local(self.pid, self.store.type(self.pid), self.detected, self.P) if self.pid else None
        self.render()

    def busy(self):
        return bool(self.pool and self.pool.get("activity"))

    def refresh_priv(self):
        self.priv_timer.stop()
        if not self.helpers_ok or self.status_proc or not self.pid:
            return
        p = QProcess(self)
        self.status_proc = p
        pid = self.pid
        p.finished.connect(lambda code, _st: self.priv_done(p, code, pid))
        p.start("pkexec", [STATUS_HELPER, "pool", pid])

    def priv_done(self, p, code, pid):
        self.status_proc = None
        try:
            out = bytes(p.readAllStandardOutput()).decode(errors="replace")
            err = bytes(p.readAllStandardError()).decode(errors="replace").strip()
            p.deleteLater()
        except RuntimeError:
            return
        if pid != self.pid:
            self.refresh_priv()
            return
        before = self.pool if self.pool and self.pool["id"] == pid and not self.pool.get("activity_pending") else None
        ended = before.get("activity_kind") if before else None
        if code == 0:
            try:
                P = json.loads(out)
                self.P = P if P.get("found") else None
                if P.get("found"):
                    if P.get("label") and P["label"] != self.store.label(pid):
                        self.store.pools()[pid]["label"] = P["label"]
                    if P.get("type") and P["type"] != self.store.type(pid):
                        self.store.pools()[pid]["type"] = P["type"]
                    self.store.save()
            except ValueError:
                self.log_line(f"The status helper returned invalid data: {out[:200]}")
        elif code in (126, 127):
            self.log_line("The status helper was not authorized by polkit. Is the policy installed?")
        else:
            self.log_line(f"The status helper failed ({code}): {err}")
        self.refresh_local()
        if ended and code == 0 and self.P and self.pool and self.pool["id"] == pid and not self.pool.get("activity"):
            self.activity_ended(pid, ended)
        self.priv_timer.start(3000 if self.busy() else 30000)

    def expect(self, pid, text, kind):
        """An operation was started; show it at once, before the status helper can see it."""
        self.pending = (pid, text, kind, time.monotonic())

    def apply_pending(self, pool):
        if not self.pending or self.pending[0] != pool["id"]:
            return
        _, text, kind, since = self.pending
        if pool["activity"] or time.monotonic() - since > 20:
            self.pending = None
            return
        pool.update(activity=(text, None, None), activity_kind=kind, activity_pending=True,
                    busy_text=model.busy_text((text, None, None)))
        if kind in ("scrub", "md-check", "md-repair"):
            pool["check_running"] = True

    def activity_ended(self, pid, kind):
        what = {"scrub": "The scrub", "balance": "The rebalance", "replace": "The drive replacement",
                "md-check": "The check", "md-repair": "The repair", "md-resync": "The resync",
                "md-recover": "The rebuild", "md-reshape": "The reshape"}.get(kind, "The running operation")
        detail = self.pool.get("check_text", "") if kind in ("scrub", "md-check", "md-repair") else ""
        text = f"{what} on “{self.store.label(pid)}” has ended."
        self.log_line(f"{text} {detail}".strip())
        quiet, self.quiet_end = self.quiet_end, None
        if quiet and quiet[0] == pid and time.monotonic() - quiet[1] < 120:
            return
        if self.pool.get("stale"):          # the drives were pulled; the pool's own message says what to do
            return
        box = QMessageBox(QMessageBox.Icon.Information, APP_NAME, f"{text}\n\n{detail}".strip(), parent=self)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    def refresh_journal(self):
        if self.journal_proc is not None:
            return
        p = QProcess(self)
        self.journal_proc = p
        p.finished.connect(lambda *_: self.journal_done(p))
        p.start(system.JOURNAL_ARGS[0], system.JOURNAL_ARGS[1:])

    def journal_done(self, p):
        self.journal_proc = None
        try:
            text = bytes(p.readAllStandardOutput()).decode(errors="replace")
            p.deleteLater()
        except RuntimeError:
            return
        self.events = system.parse_journal(text)
        self.render()

    # ------------------------------------------------------------------ rendering
    def render_sidebar(self):
        pools = self.store.pools()
        self.pool_list.blockSignals(True)
        if [self.pool_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.pool_list.count())] != list(pools):
            self.pool_list.clear()
            for pid in pools:
                it = QListWidgetItem()
                it.setData(Qt.ItemDataRole.UserRole, pid)
                self.pool_list.addItem(it)
        for i in range(self.pool_list.count()):
            it = self.pool_list.item(i)
            pid = it.data(Qt.ItemDataRole.UserRole)
            if pid == self.pid and self.pool:
                sev, text = self.pool["state"], self.pool.get("busy_text") or self.pool["title"]
            else:
                sev, text = model.quick_status(pid, self.store.type(pid), self.detected.get(pid),
                                               self.store.meta(pid).get("total_devices"))
            it.setText(f"{self.store.label(pid)}\n{self.store.type(pid)} · {text}")
            it.setIcon(dot_icon(SEV_COLOR[sev]))
            it.setToolTip(f"{self.store.type(pid)} pool {pid}")
            if pid == self.pid:
                self.pool_list.setCurrentItem(it)
        self.pool_list.blockSignals(False)

    def render(self):
        busy_admin = self.admin_proc is not None
        self.b_create.setEnabled(self.helpers_ok and not busy_admin)
        self.m_create.setEnabled(self.helpers_ok and not busy_admin)
        if not self.pid or self.pid not in self.store.pools():
            self.stack.setCurrentIndex(0)
            self.setWindowTitle(APP_NAME)
            self.pool = None
            self.render_sidebar()
            return
        self.stack.setCurrentIndex(1)
        if self.L is None:
            return
        pool = model.build(self.pid, self.store, self.L, self.P, self.events, self.blk, self.detected, self.helpers_ok)
        self.apply_pending(pool)
        self.pool = pool
        self.render_sidebar()
        btrfs = pool["type"] == "btrfs"
        mounted = pool["mounted"]
        # A pool whose drives were all unplugged is mounted, but nothing can be done with it except unmounting.
        live = (mounted or bool(pool.get("md_open"))) and not pool["stale"]
        can_admin = self.helpers_ok and not busy_admin
        members = pool["members"]
        n = pool["n_present"]

        self.title.setText(pool["label"])
        sub = [pool["mnt"] or "–"]
        if pool.get("degraded"):
            sub[0] += " (degraded)"
        if not mounted:
            sub[0] += " (not mounted)"
        if pool["fstab"]:
            sub.append("mounts at boot")
        sub.append(f"{'btrfs' if btrfs else 'mdadm + ' + (pool.get('fstype') or '?')}")
        self.subtitle.setText("  ·  ".join(sub))
        self.subtitle.setToolTip(f"Pool id: {pool['id']}")
        busy_text = pool.get("busy_text")
        set_badge(self.state_badge, pool["title"] + (f"  ·  {busy_text}" if busy_text else ""), pool["state"])
        self.setWindowTitle(f"{APP_NAME} — {busy_text}" if busy_text else APP_NAME)

        cap, used, free = pool.get("capacity"), pool.get("used"), pool.get("free")
        if cap:
            self.cap_bar.setValue(min(1000, int(1000 * (used or 0) / cap)))
            self.cap_lbl.setText(f"{system.human(used)} used of about {system.human(cap)}  ·  {system.human(free)} free"
                                 if used is not None else f"About {system.human(cap)} usable"
                                 + ("" if pool.get("exact") else "  (estimate)"))
        else:
            self.cap_bar.setValue(0)
            self.cap_lbl.setText("Capacity unknown")
        f = pool["failures"]
        missing = any(m.get("missing") for m in members) or n < (pool["n_total"] or n)
        info = [f"{n} drive{'s' if n != 1 else ''} · raw {system.human(pool.get('raw'))}", pool["level_text"],
                (f"survives losing {f} drive{'s' if f != 1 else ''}" if f else "not redundant")
                if not missing else "all drives were unplugged" if pool["stale"]
                else "REDUCED redundancy right now: a drive is missing"]
        if pool.get("profiles_text") and btrfs:
            info.append(pool["profiles_text"])
        self.info_lbl.setText("  ·  ".join(info))
        self.check_info.key = "scrub" if btrfs else "md.check"
        self.check_info.setToolTip(glossary.tooltip(self.check_info.key))
        self.check_lbl.setText(pool["check_text"] or ("" if self.helpers_ok else "Check status needs the helper tools."))

        act = pool.get("activity")
        self.act_box.setVisible(bool(act))
        if act:
            label, pct, cancel = act
            self.act_lbl.setText(f"<b>{html.escape(label)}</b><br>Keep all of the pool's drives plugged in until "
                                 "this has finished.")
            if pct is None:
                self.act_bar.setRange(0, 0)
            else:
                self.act_bar.setRange(0, 1000)
                self.act_bar.setValue(int(pct * 10))
            self.act_cancel.setVisible(bool(cancel))
            self.act_cancel.setEnabled(can_admin)
            self.act_cancel.setProperty("cmd", cancel)

        self.copy_layout.update_pool(pool)
        self.render_issues(pool, can_admin)
        self.render_cards(pool, can_admin)

        self.b_mount.setText("Unmount" if mounted else "Mount")
        self.b_mount.setIcon(icon("media-eject" if mounted else "drive-removable-media"))
        tip(self.b_mount, "Unmount the pool" + ("" if btrfs else " and stop the array") if mounted
            else "Mount the pool at " + (pool["mnt"] or "/mnt/<name>"))
        self.b_mount.setEnabled(can_admin and (mounted or n > 0))
        self.b_degraded.setVisible(not mounted and missing)
        self.b_degraded.setEnabled(can_admin and n > 0)
        self.b_eject.setEnabled(can_admin and n > 0)
        self.b_check.setText("Scrub now" if btrfs else "Check now")
        tip(self.b_check, "scrub" if btrfs else "md.check")
        self.b_check.setEnabled((mounted and live if btrfs else live) and can_admin and not pool["check_running"]
                                and not act)
        self.build_maint_menu(pool, can_admin, live, act)
        self.b_add.setEnabled(live and can_admin and not act)
        self.add_card.setEnabled(live and can_admin and not act)
        self.add_card.setToolTip(glossary.tooltip("add") if live else "Mount the pool first.")
        self.a_fstab.setChecked(bool(pool["fstab"]))
        self.a_fstab.setEnabled(can_admin and (n > 0 or bool(pool["fstab"])) and (btrfs or live or bool(pool["fstab"])))
        self.a_own.setEnabled(can_admin and mounted and pool["writable"] is False)
        self.a_open.setEnabled(mounted)
        self.a_merge.setChecked(pool["merged"])
        self.a_merge.setEnabled(can_admin and (pool["merged"] or n > 0))
        self.a_merge_fix.setVisible(btrfs and pool["merged"] and bool(pool["merge_want"])
                                    and pool["merged_sub"] != pool["merge_want"])
        self.a_merge_fix.setEnabled(can_admin)
        self.a_destroy.setEnabled(can_admin and n > 0 and not act)
        self.render_events(pool)

    def build_maint_menu(self, pool, can_admin, live, act):
        m = self.maint_menu
        m.clear()
        btrfs = pool["type"] == "btrfs"
        mounted = pool["mounted"]
        if btrfs:
            a = m.addAction("Restore redundancy (quick rebalance)", self.soft_balance)
            a.setToolTip(glossary.tooltip("rebalance"))
            a.setEnabled(mounted and can_admin and not act)
            a = m.addAction("Full rebalance (spread data evenly, slow)…", self.full_balance)
            a.setToolTip(glossary.tooltip("rebalance"))
            a.setEnabled(mounted and can_admin and not act)
            m.addSeparator()
            a = m.addAction(icon("edit-clear-history"), "Reset error counters…", self.reset_stats)
            a.setToolTip(glossary.tooltip("errors"))
            a.setEnabled(mounted and can_admin)
        else:
            a = m.addAction("Repair mismatches…", lambda: self.start_check(True))
            a.setToolTip(glossary.tooltip("md.check"))
            a.setEnabled(live and can_admin and not act)
            a = m.addAction("Grow filesystem to fill the array", self.grow_fs)
            a.setToolTip(glossary.tooltip("grow_fs"))
            a.setEnabled(mounted and can_admin and not act)
        m.addSeparator()
        a = m.addAction("Remove missing drives from the pool…", self.remove_missing)
        a.setToolTip("After a drive died and you do NOT want to replace it: shrink the pool so it no longer "
                     "waits for that drive. Only possible if the remaining drives can hold everything with "
                     "the pool's redundancy.")
        a.setEnabled(live and can_admin and not act and any(x.get("missing") for x in pool["members"]))
        self.b_maint.setEnabled(live)

    def render_issues(self, pool, can_admin):
        while self.issues_box.count():
            w = self.issues_box.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for sev, text, action in pool["issues"]:
            col = QColor(SEV_COLOR[sev])
            box = QFrame()
            box.setStyleSheet(f"QFrame {{ border-left: 4px solid {SEV_COLOR[sev]}; border-radius: 4px; "
                              f"background: rgba({col.red()},{col.green()},{col.blue()},40); }} "
                              "QLabel, QPushButton { border: none; background: transparent; }")
            h = QHBoxLayout(box)
            h.setContentsMargins(8, 4, 8, 4)
            h.addWidget(wrap(text), 1)
            if action:
                label, key = action
                b = QPushButton(label)
                b.setStyleSheet("QPushButton { border: 1px solid palette(mid); border-radius: 4px; padding: 2px 8px; }")
                b.setEnabled(can_admin)
                b.clicked.connect(lambda _=False, k=key: self.issue_action(k))
                h.addWidget(b)
            self.issues_box.addWidget(box)

    def render_cards(self, pool, can_admin):
        if self.card_type != pool["type"]:
            for card in self.cards.values():
                card.hide()
                card.deleteLater()
            self.cards, self.card_order, self.card_type = {}, None, pool["type"]
        order = [m["key"] for m in pool["members"]]
        for m in pool["members"]:
            card = self.cards.get(m["key"])
            if card is None:
                card = DriveCard(pool["type"])
                card.renameRequested.connect(self.rename_drive)
                card.replaceRequested.connect(self.replace_drive)
                self.cards[m["key"]] = card
            card.update_member(m, pool, can_admin)
        if order != self.card_order:
            for key in list(self.cards):
                if key not in order:
                    old = self.cards.pop(key)
                    old.hide()
                    old.deleteLater()
            while self.grid.count():
                self.grid.takeAt(0)
            cols = 3
            for i, key in enumerate(order + ["+"]):
                w = self.add_card if key == "+" else self.cards[key]
                self.grid.addWidget(w, i // cols, i % cols)
            self.grid.setRowStretch(len(order) // cols + 1, 1)
            self.card_order = order

    def render_events(self, pool):
        sig = (self.pid, len(pool["events"]), pool["events"][-1]["ts"] if pool["events"] else None,
               tuple(m["name"] for m in pool["members"]))
        if sig == self.events_sig:
            return
        self.events_sig = sig
        self.ev_tree.clear()
        for e in reversed(pool["events"]):
            level = {BAD: "error", WARN: "warning", OK: "info"}[e["sev"]]
            it = QTreeWidgetItem([e["ts"].replace("T", " ")[:19], e.get("drive", ""), level, e["msg"]])
            if e["sev"] != OK:
                for col in range(4):
                    it.setForeground(col, QColor(SEV_COLOR[e["sev"]]))
            self.ev_tree.addTopLevelItem(it)
        for col in range(3):
            self.ev_tree.resizeColumnToContents(col)

    # ------------------------------------------------------------------ admin runner
    def log_line(self, text):
        self.log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")

    def admin(self, args, desc, on_success=None, on_cancel=None):
        """Run the root helper. on_cancel: called if it was not allowed to start, e.g. no password was given."""
        if self.admin_proc is not None:
            QMessageBox.information(self, "Busy", "Another action is still running.")
            return
        self.log_line(f"{desc}…")
        self.admin_out = []
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.readyReadStandardOutput.connect(lambda: self.admin_read(p))
        p.finished.connect(lambda code, _st: self.admin_done(p, code, desc, on_success, on_cancel))
        self.admin_proc = p
        p.start("pkexec", [ADMIN_HELPER] + args)
        self.render()

    def admin_read(self, p):
        try:
            data = bytes(p.readAllStandardOutput()).decode(errors="replace")
        except RuntimeError:
            return
        for ln in data.splitlines():
            if ln.strip():
                self.admin_out.append(ln)
                self.log_line(ln)

    def admin_done(self, p, code, desc, on_success, on_cancel=None):
        self.admin_read(p)
        out = "\n".join(self.admin_out)
        self.admin_proc = None
        p.deleteLater()
        if code == 0:
            self.log_line(f"{desc}: done.")
            if on_success:
                on_success(out)
        elif code in (126, 127):
            self.log_line(f"{desc}: cancelled (not authorized).")
            if on_cancel:
                QTimer.singleShot(0, on_cancel)
        else:
            self.log_line(f"{desc}: FAILED (exit {code}).")
            err = next((ln for ln in reversed(self.admin_out) if ln.startswith("ERROR")), "")
            QMessageBox.warning(self, "Action failed", f"{desc} failed.\n\n{err}\n\nSee the Activity log for details.")
        self.refresh_all()

    def protect(self, key, add, on_done):
        self.admin(["protect" if add else "unprotect", key],
                   ("Protecting" if add else "Unprotecting") + " a drive", on_success=lambda _o: on_done())

    def ask_three(self, title, text, yes, no):
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        b_yes = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        b_no = box.addButton(no, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(b_no)
        box.exec()
        if box.clickedButton() is b_yes:
            return True
        if box.clickedButton() is b_no:
            return False
        return None

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    # ------------------------------------------------------------------ actions
    def issue_action(self, key):
        {"soft_balance": self.soft_balance, "check": lambda: self.start_check(False),
         "repair": lambda: self.start_check(True), "take_ownership": self.take_ownership,
         "fix_merge": self.fix_merge, "grow_fs": self.grow_fs, "mount_degraded": self.mount_degraded,
         "remount": self.remount, "umount": self.toggle_mount, "reset_stats": self.reset_stats,
         "erase_old": self.erase_old, "use_full_size": self.use_full_size, "secure": self.secure}[key]()

    def toggle_mount(self):
        pid, label = self.pid, self.store.label(self.pid)
        if not (self.L and self.L["mounted"]):
            self.admin(["mount", pid], "Mounting")
            return
        if not self.ok_to_stop("Unmount"):
            return
        if not self.pool["fstab"]:
            self.admin(["umount", pid], "Unmounting")
            return
        remove = self.ask_three(
            "Unmount pool", f"“{label}” is set to mount automatically at boot.\n\nUnmount it only for now (it comes "
            "back at the next boot if its drives are plugged in), or also stop mounting it at boot?",
            "Unmount and stop mounting at boot", "Unmount only")
        if remove is None:
            return
        self.admin(["umount", pid], "Unmounting",
                   on_success=(lambda _o: self.admin(["fstab-remove", pid], "Removing the pool from /etc/fstab"))
                   if remove else None)

    def mount_degraded(self):
        if self.confirm("Mount degraded", "Mount the pool even though a drive is missing?\n\nYour data stays "
                        "readable, but with less redundancy until the missing drive is back or replaced: a further "
                        "failure may lose data." + ("\n\nFiles written meanwhile may be stored without a second "
                                                     "copy; run Maintenance → Restore redundancy afterwards."
                                                     if self.pool["type"] == "btrfs" else "")):
            self.admin(["mount-degraded", self.pid], "Mounting degraded")

    def eject(self):
        if not self.ok_to_stop("Eject"):
            return
        if self.confirm("Eject", f"Unmount “{self.pool['label']}”"
                        + (", stop the array" if self.pool["type"] == "mdadm" else "")
                        + " and power off its drives so they can be unplugged?"):
            self.admin(["eject", self.pid], "Ejecting")

    def start_check(self, repair):
        btrfs = self.pool["type"] == "btrfs"
        if repair and not self.confirm("Repair", "Rewrite every place where copies/parity differ, using the first "
                                       "copy or the data as the reference?\n\nmdadm cannot tell which copy is "
                                       "correct, so run this only after a check found mismatches."):
            return
        pid = self.pid

        record = model.scrub_record(self.pool) if btrfs else None      # error counts before the scrub

        def done(_o):
            if btrfs:
                self.store.meta(pid)["scrub_io"] = record
            else:
                self.store.meta(pid)["last_check"] = time.time()
            self.store.save()
            self.expect(pid, "Starting the " + ("scrub" if btrfs else "repair" if repair else "check") + "…",
                        "scrub" if btrfs else "md-repair" if repair else "md-check")
        self.admin(["repair-start" if repair else "check-start", pid],
                   "Starting " + ("repair" if repair else "scrub" if btrfs else "check"), on_success=done)

    def soft_balance(self):
        p, pid = self.pool, self.pid
        self.admin(["balance", pid, "soft", p["level"], p["meta_level"] or "raid1"], "Restoring redundancy",
                   on_success=lambda _o: self.expect(pid, "Starting the rebalance…", "balance"))

    def full_balance(self):
        if self.confirm("Full rebalance", "Rewrite all data so it is spread evenly over the drives?\n\nOn slow "
                        "USB drives this takes about as long as copying everything in the pool twice. The pool "
                        "stays usable, and you can cancel it at any time."):
            pid = self.pid
            self.admin(["balance", pid, "full"], "Starting full rebalance",
                       on_success=lambda _o: self.expect(pid, "Starting the rebalance…", "balance"))

    def reset_stats(self):
        if self.confirm("Reset error counters", "Set every drive's error counters back to zero?\n\nDo this after "
                        "fixing a problem (for example a loose cable) so that new errors stand out."):
            pid = self.pid

            def done(_o):
                self.store.meta(pid)["errors_reset"] = time.time()
                self.store.save()
            self.admin(["reset-stats", pid], "Resetting error counters", on_success=done)

    def grow_fs(self):
        self.admin(["grow-fs", self.pid], "Growing the filesystem")

    def use_full_size(self):
        self.admin(["use-full-size", self.pid], "Using the full size of every drive")

    def secure(self):
        self.admin(["secure", self.pid], "Turning on nosuid and nodev")

    def erase_old(self):
        pid, old = self.pid, self.pool["old_drives"]
        drives = "\n".join(f"    {x['title']}" for x in old)
        if self.confirm("Erase old drive" + ("s" if len(old) > 1 else ""),
                        f"Erase what is left of “{self.pool['label']}” on:\n\n{drives}\n\n"
                        "The pool itself is not touched; it does not use this any more. The drive can then be used "
                        "for something else, also for a pool."):
            self.run_steps([(["erase-old", pid, f"{x['disk']}@{x['seq'] or ''}".rstrip("@")],
                             f"Erasing the old drive {x['disk']}") for x in old])

    def remove_missing(self):
        if self.confirm("Remove missing drives", "Shrink the pool so it no longer expects the missing drive(s)?\n\n"
                        "Only do this if you will not replace them. The pool must have enough space and drives "
                        "left for its redundancy level."):
            self.admin(["remove-missing", self.pid], "Removing missing drives")

    def cancel_activity(self):
        cmd = self.act_cancel.property("cmd")
        self.quiet_end = (self.pid, time.monotonic())
        if cmd == "balance-cancel":
            self.admin(["balance", self.pid, "cancel"], "Cancelling the rebalance")
        elif cmd:
            self.admin([cmd, self.pid], "Cancelling")

    def ok_to_stop(self, action):
        """Unmounting stops a running scrub or check and pauses a rebalance; other operations must finish first."""
        kind = (self.pool or {}).get("activity_kind")
        if not kind:
            return True
        text = self.pool["activity"][0]
        if kind in ("scrub", "md-check", "md-repair"):
            effect = ("It stops, and you can start it again later. Until it has run to the end, not every copy "
                      "has been checked.")
        elif kind == "balance":
            effect = "It pauses and continues the next time the pool is mounted."
        elif kind.startswith("md-"):
            effect = "It is interrupted and continues the next time the array is started."
        else:
            QMessageBox.information(self, action, f"{text}\n\nWait until it has finished, then try again.")
            return False
        if not self.confirm(action, f"{text}\n\n{action} anyway? {effect}"):
            return False
        self.quiet_end = (self.pid, time.monotonic())
        return True

    def run_steps(self, steps, on_done=None):
        """Run admin actions one after another; stop at the first that fails."""
        def next_step(_o=None):
            if steps:
                args, desc = steps.pop(0)
                self.admin(args, desc, on_success=next_step)
            elif on_done:
                on_done()
        next_step()

    def remount(self):
        """btrfs cannot take back a drive that was unplugged while mounted: mount the pool again, then scrub."""
        pid, label = self.pid, self.pool["label"]
        if not self.confirm("Remount", f"Unmount “{label}” and mount it again, so that btrfs uses the drives that "
                            "were plugged in again?\n\nA scrub starts right after. It copies over everything those "
                            "drives missed while they were away. Keep all drives plugged in until it has finished."):
            return
        if not self.ok_to_stop("Remount"):
            return
        self.quiet_end = (pid, time.monotonic())
        record = model.scrub_record(self.pool)             # error counts before the scrub

        def scrubbing():
            self.store.meta(pid)["scrub_io"] = record
            self.store.save()
            self.expect(pid, "Starting the scrub…", "scrub")
        self.run_steps([(["umount", pid], "Unmounting"), (["mount", pid], "Mounting again"),
                        (["check-start", pid], "Starting scrub")], on_done=scrubbing)

    def toggle_fstab(self):
        if self.pool["fstab"]:
            self.admin(["fstab-remove", self.pid], "Removing the pool from /etc/fstab")
        else:
            self.admin(["fstab-add", self.pid], "Adding the pool to /etc/fstab")

    def merge_args(self):
        if self.pool["type"] == "btrfs":
            return ["merge", self.pid, self.pool["merge_want"]] if self.pool["merge_want"] else None
        return ["merge", self.pid]

    def toggle_merge(self):
        if self.pool["merged"]:
            self.admin(["unmerge", self.pid], "Showing every drive in file managers again")
        elif self.merge_args():
            self.admin(self.merge_args(), "Showing the pool as one drive in file managers")

    def fix_merge(self):
        if self.merge_args():
            self.admin(self.merge_args(), "Pointing the file-manager entry at a connected drive")

    def take_ownership(self):
        self.admin(["take-ownership", self.pid], "Taking ownership of the pool folder")

    def open_folder(self):
        if self.L and self.L["mnt"]:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.L["mnt"]))

    def forget_pool(self):
        pid, label = self.pid, self.store.label(self.pid)
        steps = []

        def forget():
            self.store.forget(pid)
            self.log_line(f"Forgot pool “{label}”.")
            self.select_pool(self.store.data.get("selected"))

        intro = (f"Remove “{label}” from the list?\n\nNothing on the drives is changed. You can bring it back "
                 "with Import pool.")
        if self.pool["mounted"] or self.pool.get("md_open"):
            unmount = self.ask_three("Forget pool", intro + f"\n\nIt is mounted at {self.pool['mnt'] or '?'}. "
                                     "Unmount it too? Then its drives can be unplugged safely. If it stays mounted, "
                                     f"it keeps working, but {APP_NAME} no longer shows it.",
                                     "Unmount and forget", "Forget only")
            if unmount is None or (unmount and not self.ok_to_stop("Unmount")):
                return
            if unmount:
                steps.append((["umount", pid], "Unmounting"))
            intro = ""
        if self.pool["fstab"]:
            remove = self.ask_three("Forget pool", (intro + "\n\n" if intro else "") + f"“{label}” is set to mount "
                                    "automatically at boot. Remove that too?",
                                    "Stop mounting at boot", "Keep mounting at boot")
            if remove is None:
                return
            if remove:
                steps.append((["fstab-remove", pid], "Removing the pool from /etc/fstab"))
        elif intro and not self.confirm("Forget pool", intro):
            return
        self.run_steps(steps, on_done=forget)

    def destroy_pool(self):
        label = self.store.label(self.pid)
        text, ok = QInputDialog.getText(
            self, "Destroy pool",
            f"This unmounts “{label}”, ERASES it from all of its connected drives and removes it from /etc/fstab.\n"
            "All files in the pool are lost. Other partitions on those drives, if any, are kept.\n\n"
            f"Type the pool name ({label}) to confirm:")
        if not ok:
            return
        if text != label:
            QMessageBox.information(self, "Destroy pool", "The name did not match; nothing was changed.")
            return
        pid = self.pid
        self.admin(["destroy", pid, label], f"Destroying pool “{label}”",
                   on_success=lambda out: self.after_destroy(pid, label, out))

    def after_destroy(self, pid, label, out):
        self.store.forget(pid, remember=False)
        self.select_pool(self.store.data.get("selected"))
        warnings, drives = destroy_result(out)
        if warnings:
            QMessageBox.warning(self, "Destroy pool", f"“{label}” was erased, but not everything could be cleaned "
                                "up:\n\n" + "\n\n".join(warnings))
        if drives and self.confirm("Eject drives", f"“{label}” was erased. Power off its drives "
                                   f"({', '.join(d.partition('@')[0] for d in drives)}) so they can be unplugged?\n\n"
                                   "Choose No to keep using them, for example for a new pool."):
            self.admin(["power-off"] + drives, "Powering off the drives")

    def name_new_drive(self, pid, path, serial, name, color):
        """After a drive joined a pool: key its name by its new member UUID."""
        system.forget_udev_cache()
        system.run(["udevadm", "settle", "-t", "5"])
        sub = system.udev_props(path).get("ID_FS_UUID_SUB")
        self.store.set_drive(pid, sub, serial, name, color)

    def add_drive(self):
        if not self.pool or not (self.pool["mounted"] or self.pool.get("md_open")):
            QMessageBox.information(self, "Add drive", "Mount the pool first.")
            return
        dlg = dialogs.AddDialog(self, self.store, self.pool, protect=self.protect)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        c = dlg.picker.selected()
        d = c["disk"]
        name, color = dlg.name.text().strip() or dlg.color.currentText(), dlg.color.currentData()
        pid = self.pid
        args = ["add", pid, dialogs.dev_arg(c)] + (["--grow"] if dlg.grow.isChecked() else [])
        self.admin(args, f"Adding {d['path']} as “{name}”",
                   on_success=lambda _o: self.name_new_drive(pid, d["path"], d.get("serial"), name, color))

    def replace_drive(self, m):
        dlg = dialogs.ReplaceDialog(self, self.store, self.pool, m, protect=self.protect)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        c = dlg.picker.selected()
        d = c["disk"]
        name, color = dlg.name.text().strip() or m["name"], dlg.color.currentData()
        pid = self.pid
        if self.pool["type"] == "btrfs":
            old = str(m["slot"])
        else:
            old = m.get("path") or "missing"
        kind = "replace" if self.pool["type"] == "btrfs" else "md-recover"

        def started(_o):
            self.name_new_drive(pid, d["path"], d.get("serial"), name, color)
            self.expect(pid, "Starting the replacement…", kind)
        self.admin(["replace", pid, old, dialogs.dev_arg(c)], f"Replacing {m['name']} with {d['path']}",
                   on_success=started)

    def rename_drive(self, m):
        dlg = dialogs.RenameDialog(self, m)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.store.set_drive(self.pid, m.get("sub"), m.get("serial"), dlg.name.text().strip() or m["name"],
                                 dlg.color.currentData())
            if self.L and self.L["mounted"]:
                self.store.sync_file(self.pid, self.L["mnt"])
            self.render()

    def create_pool(self):
        if not self.helpers_ok:
            QMessageBox.information(self, "Create pool", "Install the helper tools first (sudo ./install.sh).")
            return
        self.run_create_wizard(dialogs.CreateWizard(self, self.store, protect=self.protect))

    def run_create_wizard(self, wiz):
        if wiz.exec() != QDialog.DialogCode.Accepted:
            return
        sel = wiz.drives()
        label, ptype = wiz.label(), wiz.pool_type()
        merge = wiz.p_opts.merge.isChecked()
        names, used = [], set()
        for c in sel:
            prev = self.store.suggestion(c["disk"].get("serial"))
            names.append(dict(prev) if prev else None)
            if prev:
                used.add(prev.get("color"))
        free = [c for c in COLORS if c[1] not in used] or COLORS
        k = 0
        for i, nm in enumerate(names):
            if nm is None:
                names[i] = {"name": free[k % len(free)][0], "color": free[k % len(free)][1]}
                k += 1
        args = wiz.args()
        level = wiz.level()
        meta = wiz.metadata() if ptype == "btrfs" else None

        def created(out):
            m = re.search(r"POOL_ID=(\S+)", out)
            if not m:
                self.log_line("Could not read the new pool's id; use Import pool to add it.")
                return
            pid = m.group(1)
            self.store.add_pool(pid, ptype, label)
            mt = self.store.meta(pid)
            mt["total_devices"] = len(sel)
            mt["profiles"] = {"data": level, "metadata": meta} if ptype == "btrfs" else {"level": level}
            system.forget_udev_cache()
            system.run(["udevadm", "settle", "-t", "5"])
            first_sub = None
            for c, nm in zip(sel, names, strict=True):
                sub = system.udev_props(c["disk"]["path"]).get("ID_FS_UUID_SUB")
                first_sub = first_sub or sub
                self.store.set_drive(pid, sub, c["disk"].get("serial"), nm["name"], nm["color"])
            self.select_pool(pid)
            if merge:
                margs = ["merge", pid] + ([first_sub] if ptype == "btrfs" and first_sub else [])
                if ptype == "mdadm" or first_sub:
                    self.admin(margs, "Showing the pool as one drive in file managers")

        def cancelled():
            wiz.p_sum.show_cancelled()
            self.run_create_wizard(wiz)             # with everything still filled in

        self.admin(args, f"Creating {ptype} pool “{label}” from {len(sel)} drives", on_success=created,
                   on_cancel=cancelled)

    def import_pool(self):
        dlg = dialogs.ImportDialog(self, self.store, self.helpers_ok)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        p = dlg.selected()
        pid = p["id"]
        self.store.add_pool(pid, p["type"], p["label"])
        if p.get("total_devices"):
            self.store.meta(pid)["total_devices"] = p["total_devices"]
            self.store.save()
        self.log_line(f"Imported pool “{p['label'] or pid[:8]}”.")
        self.select_pool(pid)
        steps = []
        if dlg.mount.isEnabled() and dlg.mount.isChecked():
            steps.append((["mount-degraded" if p.get("some_missing") else "mount", pid], "Mounting"))
        if dlg.fstab.isEnabled() and dlg.fstab.isChecked():
            steps.append((["fstab-add", pid], "Adding the pool to /etc/fstab"))
        if dlg.merge.isEnabled() and dlg.merge.isChecked():
            if p["type"] == "btrfs":
                present = sorted((d for d in p["devices"] if not d["missing"] and d.get("sub")),
                                 key=lambda d: d.get("slot") or 0)
                if present:
                    steps.append((["merge", pid, present[0]["sub"]], "Showing the pool as one drive in file managers"))
            else:
                steps.append((["merge", pid], "Showing the pool as one drive in file managers"))

        self.run_steps(steps)

    def copy_diagnostics(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            models = [self.pool] if self.pool else []
            text = dialogs.diagnostics(models)
        finally:
            QApplication.restoreOverrideCursor()
        dialogs.DiagnosticsDialog(self, text).exec()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("usbpool")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
