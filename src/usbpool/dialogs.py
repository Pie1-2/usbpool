# SPDX-License-Identifier: GPL-3.0-or-later
"""Dialogs: drive picker, create wizard, add/replace/import/rename, glossary, about, diagnostics."""
import json
import os
import platform
import re

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit,
    QPushButton, QRadioButton, QSplitter, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
    QWizard, QWizardPage,
)

from . import backends, help as glossary, system
from .config import APP_NAME, REPO_URL, STATUS_HELPER, VERSION
from .system import CLASS_ICON, CLASS_TEXT, human
from .widgets import BAD, COLORS, SEV_COLOR, WARN, InfoButton, LayoutDiagram, color_combo, icon, tip, with_info, wrap

GIB = 1 << 30
LABEL_RE = r"[A-Za-z0-9_-]{1,32}"
BACKUP_SIZE = 200 * GIB


def red(text):
    return f"<span style='color:{SEV_COLOR[BAD]}'>{text}</span>"


def orange(text):
    return f"<span style='color:{SEV_COLOR[WARN]}'>{text}</span>"


# ----------------------------------------------------------------------------- drive picker

def candidates(store, hide_pool=None):
    """USB drives with (problem or None, warning or None) — an unprivileged mirror of the helper's checks."""
    conf = system.load_sys_conf()
    allow_loop = conf.get("ALLOW_LOOP", "no") == "yes"
    seqs = system.disk_seqs()       # before lsblk: if a drive changes in between, the helper refuses it
    blk = system.lsblk_all()
    sys_disks = system.system_disk_names(blk)
    specs = system.fstab_specs()
    pools = system.detect_pools(blk)
    out = []
    for d in blk:
        if d.get("type") == "loop":
            if not allow_loop or not d.get("size") or int(d["size"]) == 0:
                continue
        elif d.get("type") != "disk" or d.get("tran") != "usb":
            continue
        if d["name"] in sys_disks:
            continue
        pool_of = None
        for pid, e in pools.items():
            if any(x["path"] == d["path"] for x in e["disks"]):
                pool_of = (pid, e)
        if hide_pool and pool_of and pool_of[0] == hide_pool:
            continue
        problem = warn = None
        key = system.drive_key(d) if d.get("type") == "disk" else None
        mounted = [m for n in system.walk(d) for m in (n.get("mountpoints") or []) if m]
        size = int(d.get("size") or 0)
        if key and key in conf["PROTECTED_SET"]:
            problem = "protected (never offered)"
        elif mounted:
            problem = f"in use, mounted at {mounted[0]}"
        elif pool_of and (pool_of[0] in store.pools() or len(pool_of[1]["disks"]) > 1):
            problem = f"part of pool “{store.label(pool_of[0]) if pool_of[0] in store.pools() else pool_of[1]['label'] or pool_of[0][:8]}”"
        elif any(system.node_specs(n) & specs for n in system.walk(d)):
            problem = "used in /etc/fstab or /etc/crypttab"
        elif system.kept_content(d):
            problem = f"holds {system.kept_content(d)} (never erased)"
        elif size < GIB:
            problem = "smaller than 1 GiB"
        if not problem and system.has_content(d) and system.drive_class(d) in ("hdd", "ssd") and size >= BACKUP_SIZE:
            warn = "This looks like it could be a backup or data drive. Make sure you really want to erase it."
        out.append({"disk": d, "problem": problem, "warn": warn, "key": key, "size": size,
                    "cls": system.drive_class(d), "content": system.has_content(d), "seq": seqs.get(d["name"])})
    return out


def dev_arg(c):
    """Helper argument for a picked drive. The sequence number makes the helper refuse if /dev/sdX has
    become a different drive since the list was made."""
    return c["disk"]["path"] + (f"@{c['seq']}" if c.get("seq") else "")


class DrivePicker(QWidget):
    """Tree of USB drives. multi=True: tick drives to use; drives with data also need their own erase tick."""
    changed = Signal()

    def __init__(self, store, hide_pool=None, multi=False, protect=None):
        super().__init__()
        self.store, self.hide_pool, self.multi, self.protect = store, hide_pool, multi, protect
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("<b>USB drives</b> (plug them in, then press Rescan). Internal disks are never shown."))
        row.addStretch()
        rescan = QPushButton(icon("view-refresh"), "Rescan")
        tip(rescan, "Look again for USB drives.")
        rescan.clicked.connect(self.rescan)
        row.addWidget(rescan)
        v.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Drive", "Size", "Currently on it", "Erase?"] if multi else
                                  ["Drive", "Size", "Currently on it"])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(170)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.context_menu)
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.currentItemChanged.connect(lambda *_: self.changed.emit())
        v.addWidget(self.tree)
        self.note = wrap("", "color: palette(placeholder-text);")
        v.addWidget(self.note)
        self.rescan()

    def rescan(self):
        system.forget_udev_cache()
        self.tree.blockSignals(True)
        self.tree.clear()
        found = candidates(self.store, self.hide_pool)
        for c in found:
            d = c["disk"]
            name = self.store.suggestion(d.get("serial")).get("name")
            title = f"{system.disk_title(d)}  ·  {d['path']}" + (f"  ·  “{name}”" if name else "")
            it = QTreeWidgetItem([title, human(c["size"]),
                                  c["problem"] or system.contents_text(d)])
            it.setIcon(0, icon(CLASS_ICON.get(c["cls"], "drive-harddisk")))
            it.setData(0, Qt.ItemDataRole.UserRole, c)
            ttip = (f"<b>{CLASS_TEXT.get(c['cls'])}</b><br>{system.disk_title(d)}<br>{d['path']}"
                    + (f"<br>Serial: {d['serial']}" if d.get("serial") else "<br>No serial number reported")
                    + (f"<br>Contents: {system.contents_text(d)}"))
            it.setToolTip(0, ttip)
            if c["problem"]:
                it.setFlags(Qt.ItemFlag.NoItemFlags)
                it.setToolTip(2, f"Not offered: {c['problem']}")
            elif self.multi:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Unchecked)
                if c["content"]:
                    it.setCheckState(3, Qt.CheckState.Unchecked)
                    it.setText(3, "Yes, erase it")
                    it.setToolTip(3, "This drive has data on it. Tick to confirm that it may be erased.")
                else:
                    it.setText(3, "(empty)")
            if c["warn"]:
                it.setForeground(2, Qt.GlobalColor.red)
                it.setToolTip(2, c["warn"])
            self.tree.addTopLevelItem(it)
        if not found:
            it = QTreeWidgetItem(["No USB drives found. Plug one in and press Rescan.", "", ""])
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.tree.addTopLevelItem(it)
        for col in range(1, self.tree.columnCount()):
            self.tree.resizeColumnToContents(col)
        self.tree.blockSignals(False)
        self.note.setText("Right-click a drive to never offer it again (e.g. a backup drive)." if self.protect else "")
        self.changed.emit()

    def _item_changed(self, it, col):
        self.changed.emit()

    def context_menu(self, pos):
        it = self.tree.itemAt(pos)
        c = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not c or not c.get("key") or not self.protect:
            return
        m = QMenu(self)
        m.setToolTipsVisible(True)
        protected = (c["problem"] or "").startswith("protected")
        a = m.addAction(icon("security-high"), "Offer this drive again" if protected else "Never offer this drive")
        a.setToolTip(glossary.tooltip("protect"))
        if m.exec(self.tree.viewport().mapToGlobal(pos)) is a:
            self.protect(c["key"], not protected, self.rescan)

    def _items(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def checked(self):
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self._items()
                if it.data(0, Qt.ItemDataRole.UserRole) and it.flags() & Qt.ItemFlag.ItemIsUserCheckable
                and it.checkState(0) == Qt.CheckState.Checked]

    def unconfirmed(self):
        """Checked drives that hold data but whose erase box is not ticked."""
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self._items()
                if it.data(0, Qt.ItemDataRole.UserRole) and it.flags() & Qt.ItemFlag.ItemIsUserCheckable
                and it.checkState(0) == Qt.CheckState.Checked
                and it.data(0, Qt.ItemDataRole.UserRole)["content"] and it.checkState(3) != Qt.CheckState.Checked]

    def selected(self):
        it = self.tree.currentItem()
        if it and it.flags() & Qt.ItemFlag.ItemIsEnabled:
            return it.data(0, Qt.ItemDataRole.UserRole)
        return None


class ConfirmButtons(QWidget):
    """Erase confirmation checkbox plus OK/Cancel."""

    def __init__(self, dialog, ok_text, icon_name="dialog-ok"):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.confirm = QCheckBox()
        v.addWidget(self.confirm)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setIcon(icon(icon_name))
        bb.accepted.connect(dialog.accept)
        bb.rejected.connect(dialog.reject)
        v.addWidget(bb)


# ----------------------------------------------------------------------------- create wizard

class CreateWizard(QWizard):
    def __init__(self, parent, store, protect=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Create a new pool")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.resize(820, 700)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.tools = {t: system.have(t) for t in ("mkfs.btrfs", "mdadm", "mkfs.ext4", "mkfs.xfs")}
        self.p_type = TypePage(self)
        self.p_drives = DrivesPage(self, protect)
        self.p_opts = OptionsPage(self)
        self.p_sum = SummaryPage(self)
        for p in (self.p_type, self.p_drives, self.p_opts, self.p_sum):
            self.addPage(p)
        self.setButtonText(QWizard.WizardButton.FinishButton, "Erase drives and create")

    # state helpers
    def pool_type(self):
        return "mdadm" if self.p_type.r_md.isChecked() else "btrfs"

    def level(self):
        return self.p_type.level.currentData()

    def drives(self):
        return self.p_drives.picker.checked() if hasattr(self, "p_drives") else []

    def n(self):
        return len(self.drives())

    def metadata(self):
        m = self.p_opts.meta.currentData()
        return m if m and m != "auto" else backends.btrfs_metadata_for(self.level(), self.n())

    def filesystem(self):
        return self.p_opts.fs.currentData()

    def label(self):
        return self.p_opts.name.text().strip()

    def args(self):
        devs = [dev_arg(c) for c in self.drives()]
        fstab = "yes" if self.p_opts.fstab.isChecked() else "no"
        if self.pool_type() == "btrfs":
            return ["create", "btrfs", self.label(), self.level(), self.metadata(), fstab] + devs
        return ["create", "mdadm", self.label(), self.level(), self.filesystem(), fstab] + devs


class TypePage(QWizardPage):
    def __init__(self, wiz):
        super().__init__()
        self.wiz = wiz
        wiz.p_type = self
        self.setTitle("1 · Pool type and redundancy")
        self.setSubTitle("How the pool stores your files, and how many drives may fail without losing anything.")
        v = QVBoxLayout(self)
        box = QGroupBox("Pool type")
        bl = QVBoxLayout(box)
        self.r_btrfs = QRadioButton("btrfs — checksums every block, repairs silent corruption, mixed drive sizes "
                                    "(recommended)")
        self.r_md = QRadioButton("mdadm — classic Linux RAID with ext4 or xfs, safe RAID5/6 parity")
        grp = QButtonGroup(self)
        for r, key in ((self.r_btrfs, "type.btrfs"), (self.r_md, "type.mdadm")):
            grp.addButton(r)
            row = QHBoxLayout()
            row.addWidget(r)
            row.addWidget(InfoButton(key))
            row.addStretch()
            bl.addLayout(row)
            r.setToolTip(glossary.tooltip(key))
        self.r_btrfs.setChecked(True)
        self.missing = wrap("")
        bl.addWidget(self.missing)
        if not wiz.tools["mkfs.btrfs"]:
            self.r_btrfs.setEnabled(False)
            self.r_md.setChecked(True)
        if not wiz.tools["mdadm"] or not (wiz.tools["mkfs.ext4"] or wiz.tools["mkfs.xfs"]):
            self.r_md.setEnabled(False)
        hints = [f"{name} needs: <code>{system.install_hint(tool)}</code>" for name, tool, ok in
                 (("btrfs", "mkfs.btrfs", wiz.tools["mkfs.btrfs"]), ("mdadm", "mdadm", wiz.tools["mdadm"]))
                 if not ok]
        self.missing.setText(orange("Not installed — " + "; ".join(hints)) if hints else "")
        v.addWidget(box)

        lv = QGroupBox("Redundancy")
        ll = QVBoxLayout(lv)
        row = QHBoxLayout()
        self.level = QComboBox()
        self.level.setMinimumWidth(360)
        self.level_info = InfoButton("btrfs.raid1")
        row.addWidget(self.level)
        row.addWidget(self.level_info)
        row.addStretch()
        ll.addLayout(row)
        self.experimental = QCheckBox("Show experimental btrfs levels (RAID5/RAID6)")
        self.experimental.setToolTip(glossary.tooltip("btrfs.raid56"))
        ll.addWidget(self.experimental)
        self.level_text = wrap("")
        ll.addWidget(self.level_text)
        ll.addWidget(with_info("<b>How data is spread</b> (example)", "layout", stretch=True))
        self.diagram = LayoutDiagram()
        ll.addWidget(self.diagram)
        v.addWidget(lv)
        v.addStretch()
        self.r_btrfs.toggled.connect(self.fill_levels)
        self.experimental.toggled.connect(self.fill_levels)
        self.level.currentIndexChanged.connect(self.update_state)
        self.fill_levels()

    def fill_levels(self):
        cur = self.level.currentData()
        self.level.blockSignals(True)
        self.level.clear()
        ptype = self.wiz.pool_type()
        self.experimental.setVisible(ptype == "btrfs")
        for key, info in backends.levels(ptype).items():
            if info.get("experimental") and not self.experimental.isChecked():
                continue
            self.level.addItem(info["name"] + ("  (recommended)" if info.get("recommended") else ""), key)
            self.level.setItemData(self.level.count() - 1, glossary.tooltip(info["help"]), Qt.ItemDataRole.ToolTipRole)
        i = self.level.findData(cur)
        self.level.setCurrentIndex(i if i >= 0 else 0)
        self.level.blockSignals(False)
        self.update_state()

    def update_state(self):
        ptype, lvl = self.wiz.pool_type(), self.level.currentData()
        if not lvl:
            return
        info = backends.levels(ptype)[lvl]
        self.level_info.key = info["help"]
        self.level_info.setToolTip(glossary.tooltip(info["help"]))
        n = max(info["min"], self.wiz.n() or (3 if info["min"] <= 3 else info["min"]))
        f = backends.failures_survived(ptype, lvl, n)
        surv = (f"survives losing <b>{'any ' if f else ''}{f} drive{'s' if f != 1 else ''}</b>" if f
                else red("<b>no drive may fail</b> — this is not redundant"))
        self.level_text.setText(f"{glossary.text(info['help'])}<br><br>Needs at least <b>{info['min']}</b> drives. "
                                f"With {n} drives it {surv}.")
        self.diagram.set_layout(ptype, lvl, [(f"Drive {i + 1}", COLORS[i % len(COLORS)][1]) for i in range(n)])


class DrivesPage(QWizardPage):
    def __init__(self, wiz, protect):
        super().__init__()
        self.wiz = wiz
        self.setTitle("2 · Drives")
        self.setSubTitle("Tick the drives for the pool. Everything on them will be erased.")
        v = QVBoxLayout(self)
        self.picker = DrivePicker(wiz.store, multi=True, protect=protect)
        v.addWidget(self.picker, 1)
        self.result = wrap("")
        v.addWidget(with_info("<b>Result</b>", "capacity", stretch=True))
        v.addWidget(self.result)
        self.picker.changed.connect(self.update_state)

    def initializePage(self):
        self.update_state()

    def update_state(self):
        ptype, lvl = self.wiz.pool_type(), self.wiz.level()
        info = backends.levels(ptype)[lvl]
        sel = self.picker.checked()
        sizes = [c["size"] for c in sel]
        lines = []
        if len(sel) < info["min"]:
            lines.append(f"Select at least {info['min']} drives for {info['short']} ({len(sel)} selected).")
        else:
            cap = backends.usable(ptype, lvl, sizes)
            f = backends.failures_survived(ptype, lvl, len(sel))
            lines.append(f"<b>{human(cap)}</b> usable from {len(sel)} drives ({human(sum(sizes))} raw). "
                         + (f"Survives losing {f} drive{'s' if f != 1 else ''}." if f else red("Not redundant.")))
            w = backends.mixed_sizes_warning(ptype, sizes)
            if w:
                lines.append(orange(w))
            if ptype == "btrfs" and cap and sizes:
                waste = sum(sizes) - cap * (backends.COPIES.get(lvl, 1) if info["kind"] in ("mirror", "raid10", "md-mirror") else 1)
                if info["kind"] == "mirror" and waste > 2 * GIB:
                    lines.append(orange(f"About {human(waste)} cannot be used: one drive is much larger than the others."))
            classes = {c["cls"] for c in sel}
            if "stick" in classes and classes & {"ssd", "hdd"}:
                lines.append("Mixing sticks with SSDs/hard drives works, but the pool runs at the speed of the slowest drive.")
        missing = self.picker.unconfirmed()
        if missing:
            lines.append(red("Tick “Yes, erase it” for: " + ", ".join(c["disk"]["path"] for c in missing)))
        for c in sel:
            if c["warn"]:
                lines.append(red(f"{c['disk']['path']}: {c['warn']}"))
        self.result.setText("<br>".join(lines))
        self.wiz.p_type.update_state()
        self.completeChanged.emit()

    def isComplete(self):
        info = backends.levels(self.wiz.pool_type())[self.wiz.level()]
        return len(self.picker.checked()) >= info["min"] and not self.picker.unconfirmed()


class OptionsPage(QWizardPage):
    def __init__(self, wiz):
        super().__init__()
        self.wiz = wiz
        self.setTitle("3 · Name and options")
        v = QVBoxLayout(self)
        form = QFormLayout()
        labels = {e.get("label") for e in wiz.store.pools().values()}
        n = 1
        while f"pool{n}" in labels:
            n += 1
        self.name = QLineEdit(f"pool{n}")
        self.name.setValidator(QRegularExpressionValidator(LABEL_RE))
        self.name.setToolTip("Letters, digits, '-' and '_'. Also used for the folder /mnt/<name> and the "
                             "drive name in file managers.")
        form.addRow(with_info("Pool name:", "mountpoint"), self.name)
        self.fs = QComboBox()
        for fs, (tool, _maxlen, key) in backends.MD_FILESYSTEMS.items():
            self.fs.addItem(f"{fs}" + ("" if wiz.tools.get(tool) else f"  (not installed: {system.install_hint(tool)})"), fs)
            self.fs.setItemData(self.fs.count() - 1, glossary.tooltip(key), Qt.ItemDataRole.ToolTipRole)
            if not wiz.tools.get(tool):
                self.fs.model().item(self.fs.count() - 1).setEnabled(False)
        self.fs_row = with_info(self.fs, "fs.ext4")
        form.addRow("Filesystem:", self.fs_row)
        self.compress = QLabel("zstd:1 (on)")
        self.compress_row = with_info(self.compress, "compression")
        form.addRow("Compression:", self.compress_row)
        self.bitmap = QLabel("write-intent bitmap (on)")
        self.bitmap_row = with_info(self.bitmap, "md.bitmap")
        form.addRow("Resync speed-up:", self.bitmap_row)
        v.addLayout(form)
        self.fstab = QCheckBox("Mount automatically at boot")
        self.fstab.setChecked(True)
        self.merge = QCheckBox("Show the pool as one drive in file managers")
        self.merge.setChecked(True)
        v.addWidget(with_info(self.fstab, "fstab", stretch=True))
        v.addWidget(with_info(self.merge, "filemanager", stretch=True))
        self.adv = QGroupBox("Advanced")
        self.adv.setCheckable(True)
        self.adv.setChecked(False)
        al = QFormLayout(self.adv)
        self.meta = QComboBox()
        al.addRow(with_info("Metadata copies (btrfs):", "metadata"), self.meta)
        v.addWidget(self.adv)
        self.note = wrap("")
        v.addWidget(self.note)
        v.addStretch()
        self.name.textChanged.connect(self.update_state)
        self.fs.currentIndexChanged.connect(self.update_state)
        self.adv.toggled.connect(self.update_state)

    def initializePage(self):
        btrfs = self.wiz.pool_type() == "btrfs"
        for w, show in ((self.fs_row, not btrfs), (self.compress_row, btrfs), (self.bitmap_row, not btrfs)):
            w.setVisible(show)
            lbl = self.layout().itemAt(0).layout().labelForField(w)
            if lbl:
                lbl.setVisible(show)
        self.adv.setVisible(btrfs)
        self.meta.blockSignals(True)
        self.meta.clear()
        auto = backends.btrfs_metadata_for(self.wiz.level(), self.wiz.n())
        self.meta.addItem(f"Automatic ({auto.upper()})", "auto")
        for p in ("raid1", "raid1c3", "raid1c4"):
            if backends.BTRFS[p]["min"] <= self.wiz.n():
                self.meta.addItem(p.upper(), p)
        self.meta.blockSignals(False)
        if self.fs.currentIndex() < 0 or not self.fs.model().item(self.fs.currentIndex()).isEnabled():
            for i in range(self.fs.count()):
                if self.fs.model().item(i).isEnabled():
                    self.fs.setCurrentIndex(i)
                    break
        self.update_state()

    def max_len(self):
        if self.wiz.pool_type() == "btrfs":
            return 32
        return backends.MD_FILESYSTEMS.get(self.fs.currentData() or "ext4")[1]

    def update_state(self):
        name = self.name.text()
        problems = []
        if not re.fullmatch(LABEL_RE, name or ""):
            problems.append("Enter a name (letters, digits, '-' and '_').")
        elif len(name) > self.max_len():
            problems.append(f"{self.fs.currentData()} allows names of at most {self.max_len()} characters.")
        if name in {e.get("label") for e in self.wiz.store.pools().values()}:
            problems.append("You already have a pool with that name.")
        if not self.adv.isChecked() and self.meta.count():
            self.meta.setCurrentIndex(0)
        self.meta.setEnabled(self.adv.isChecked())
        self.note.setText(red("<br>".join(problems)) if problems else
                          f"The pool will appear at <b>/mnt/{name}</b> (or /mnt/usbpool-… if that folder is taken).")
        self.completeChanged.emit()

    def isComplete(self):
        name = self.name.text()
        return bool(re.fullmatch(LABEL_RE, name or "")) and len(name) <= self.max_len() and \
            name not in {e.get("label") for e in self.wiz.store.pools().values()}


class SummaryPage(QWizardPage):
    def __init__(self, wiz):
        super().__init__()
        self.wiz = wiz
        self.setTitle("4 · Check and confirm")
        v = QVBoxLayout(self)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.text)
        self.confirm_lbl = QLabel()
        self.confirm = QLineEdit()
        v.addWidget(self.confirm_lbl)
        v.addWidget(self.confirm)
        self.cancelled = wrap(orange("The admin password was not confirmed, so nothing was erased or created. Your "
                                     "choices are still here: try again, go back to change them, or cancel."))
        self.cancelled.hide()
        v.addWidget(self.cancelled)
        v.addStretch()
        self.confirm.textChanged.connect(lambda: self.completeChanged.emit())

    def show_cancelled(self):
        self.cancelled.show()

    def needs_typing(self):
        return any(c["content"] for c in self.wiz.drives())

    def initializePage(self):
        w = self.wiz
        self.cancelled.hide()
        ptype, lvl = w.pool_type(), w.level()
        info = backends.levels(ptype)[lvl]
        sel = w.drives()
        cap = backends.usable(ptype, lvl, [c["size"] for c in sel])
        f = backends.failures_survived(ptype, lvl, len(sel))
        rows = [("Name", f"{w.label()}  →  /mnt/{w.label()}"),
                ("Type", "btrfs" if ptype == "btrfs" else f"mdadm + {w.filesystem()}"),
                ("Redundancy", f"{info['name']} — " + (f"survives losing {f} drive{'s' if f != 1 else ''}" if f
                                                       else red("not redundant"))),
                ("Usable space", f"about {human(cap)}")]
        if ptype == "btrfs":
            rows.append(("Metadata", w.metadata().upper()))
        rows.append(("At boot", "mounts automatically" if w.p_opts.fstab.isChecked() else "mount by hand"))
        rows.append(("File managers", "one drive" if w.p_opts.merge.isChecked() else "every drive shown"))
        erase = "".join(f"<li>{c['disk']['path']} — {system.disk_title(c['disk'])}, {human(c['size'])}"
                        f" — <i>{system.contents_text(c['disk'])}</i></li>" for c in sel)
        html = "<table cellspacing=4>" + "".join(f"<tr><td><b>{k}:</b></td><td>{v}</td></tr>" for k, v in rows) + "</table>"
        html += f"<p>{red('<b>These drives will be erased:</b>')}<ul>{erase}</ul></p>"
        if ptype == "mdadm":
            html += ("<p>The array starts with an initial sync that reads and writes every drive completely. "
                     "The pool can be used meanwhile, but redundancy is only complete once it finishes "
                     "(it can take hours on USB).</p>")
        self.text.setText(html)
        typing = self.needs_typing()
        self.confirm_lbl.setVisible(typing)
        self.confirm.setVisible(typing)
        self.confirm_lbl.setText(f"Some of these drives hold data. Type the pool name (<b>{w.label()}</b>) to confirm:")
        self.confirm.clear()

    def isComplete(self):
        return not self.needs_typing() or self.confirm.text() == self.wiz.label()


# ----------------------------------------------------------------------------- add / replace / rename

class AddDialog(QDialog):
    def __init__(self, parent, store, pool, protect=None):
        super().__init__(parent)
        self.pool = pool
        self.setWindowTitle(f"Add a drive to “{pool['label']}”")
        self.resize(760, 600)
        v = QVBoxLayout(self)
        if pool["type"] == "btrfs":
            v.addWidget(wrap("The new drive is <b>erased</b> and becomes part of the pool right away. Drives of "
                             "different sizes are fine."))
        else:
            v.addWidget(wrap("The new drive is <b>erased</b> and added to the array. The array is then "
                             "<b>reshaped</b> to use it, which rewrites everything and can take many hours on USB. "
                             "Keep all drives connected until it finishes."))
            v.addWidget(with_info("What is a reshape?", "md.reshape", stretch=True))
        self.picker = DrivePicker(store, hide_pool=pool["id"], protect=protect)
        v.addWidget(self.picker, 1)
        form = QFormLayout()
        self.name = QLineEdit()
        used = {m.get("color") for m in pool["members"]}
        free = next((c for c in COLORS if c[1] not in used), COLORS[0])
        self.color = color_combo(free[1])
        self.name.setText(free[0])
        form.addRow("Name:", self.name)
        form.addRow("Color:", self.color)
        self.capacity = QLabel()
        form.addRow(with_info("Usable space:", "capacity"), self.capacity)
        v.addLayout(form)
        if pool["type"] == "btrfs":
            self.grow = QCheckBox("Spread existing data onto the new drive now (full rebalance; slow on USB)")
            self.grow.setToolTip(glossary.tooltip("rebalance"))
            self.grow.setChecked(False)
        else:
            self.grow = QCheckBox("Grow the array onto the new drive now (reshape). Untick to add it as a hot spare "
                                  "that takes over automatically when a drive fails.")
            self.grow.setToolTip(glossary.tooltip("md.reshape"))
            self.grow.setChecked(True)
        v.addWidget(self.grow)
        self.cb = ConfirmButtons(self, "Erase and add", "list-add")
        v.addWidget(self.cb)
        self.picker.changed.connect(self.update_state)
        self.cb.confirm.toggled.connect(self.update_state)
        self.grow.toggled.connect(self.update_state)
        self.color.currentIndexChanged.connect(self.color_named)
        self.update_state()

    def color_named(self):
        if not self.name.text() or self.name.text() in [c for c, _ in COLORS]:
            self.name.setText(self.color.currentText())

    def update_state(self):
        c = self.picker.selected()
        p = self.pool
        sizes = [m.get("size") or 0 for m in p["members"] if not m.get("missing")]
        now = backends.usable(p["type"], p["level"], sizes)
        if c:
            grows = p["type"] == "btrfs" or self.grow.isChecked()
            after = backends.usable(p["type"], p["level"], sizes + [c["size"]]) if grows else now
            note = ""
            if p["type"] == "mdadm" and sizes and c["size"] < min(sizes):
                note = red("  — too small: it must be at least as large as the smallest drive.")
            if p["type"] == "mdadm" and p["level"] == "raid10" and grows:
                note = orange("  — RAID10 arrays can only be grown with tricky reshapes; add it as a spare instead.")
            self.capacity.setText(f"{human(now)} → <b>{human(after)}</b> (estimate){note}")
            self.cb.confirm.setText(f"Erase everything on {system.disk_title(c['disk'])} ({c['disk']['path']}, "
                                    f"{human(c['size'])}: {system.contents_text(c['disk'])})")
            ok = not (p["type"] == "mdadm" and sizes and c["size"] < min(sizes))
        else:
            self.capacity.setText(f"{human(now)} now (estimate)")
            self.cb.confirm.setText("Erase everything on the selected drive")
            ok = False
        self.cb.confirm.setEnabled(ok)
        if not ok:
            self.cb.confirm.setChecked(False)
        self.cb.ok.setEnabled(ok and self.cb.confirm.isChecked())


class ReplaceDialog(QDialog):
    def __init__(self, parent, store, pool, member, protect=None):
        super().__init__(parent)
        self.member, self.pool = member, pool
        self.setWindowTitle(f"Replace {member['name']}")
        self.resize(760, 560)
        v = QVBoxLayout(self)
        what = "missing drive" if member.get("missing") else f"drive “{member['name']}”"
        v.addWidget(wrap(f"Rebuilds everything that belongs on the {what} onto a new drive, which then takes its "
                         "place. The new drive is <b>erased</b> and must be at least as large"
                         + (f" ({human(member.get('size'))})" if member.get("size") else "")
                         + ". This runs in the background; the pool stays usable."))
        self.picker = DrivePicker(store, hide_pool=pool["id"], protect=protect)
        v.addWidget(self.picker, 1)
        form = QFormLayout()
        self.name = QLineEdit(member["name"])
        self.color = color_combo(member.get("color"))
        form.addRow("Name for the new drive:", self.name)
        form.addRow("Color:", self.color)
        self.note = wrap("")
        form.addRow("", self.note)
        v.addLayout(form)
        self.cb = ConfirmButtons(self, "Erase and replace", "view-refresh")
        v.addWidget(self.cb)
        self.picker.changed.connect(self.update_state)
        self.cb.confirm.toggled.connect(self.update_state)
        self.update_state()

    def update_state(self):
        c = self.picker.selected()
        need = int(self.member.get("size") or 0)
        big = bool(c) and c["size"] >= need
        note = ""
        if c and not big:
            note = red("This drive is smaller than the one it would replace.")
        elif c and need and c["size"] > need * 1.01:
            note = (f"This drive is larger. The pool uses {human(need)} of it at first. "
                    + ("If the rest is of use to the pool, a “Use full size” button appears after the replacement."
                       if self.pool["type"] == "btrfs" else "mdadm uses the same amount of space on every drive."))
        self.note.setText(note)
        self.cb.confirm.setEnabled(big)
        if not big:
            self.cb.confirm.setChecked(False)
        self.cb.confirm.setText(f"Erase everything on {system.disk_title(c['disk'])} ({c['disk']['path']})" if c
                                else "Erase everything on the selected drive")
        self.cb.ok.setEnabled(big and self.cb.confirm.isChecked())


class RenameDialog(QDialog):
    def __init__(self, parent, member):
        super().__init__(parent)
        self.setWindowTitle("Rename drive")
        form = QFormLayout(self)
        form.addRow(wrap("Names are stored on the pool itself, so they show up on any computer with usbpool."))
        self.name = QLineEdit(member["name"])
        self.color = color_combo(member.get("color"))
        form.addRow("Name:", self.name)
        form.addRow("Color:", self.color)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)


# ----------------------------------------------------------------------------- import

class ImportDialog(QDialog):
    def __init__(self, parent, store, helpers_ok):
        super().__init__(parent)
        self.setWindowTitle("Import a pool")
        self.resize(780, 500)
        self.store, self.helpers_ok = store, helpers_ok
        v = QVBoxLayout(self)
        v.addWidget(wrap("Pools found on the USB drives plugged into this computer (btrfs and mdadm). Importing adds "
                         "a pool to the list; nothing on the drives is changed. Pools made on another computer "
                         "work the same way."))
        row = QHBoxLayout()
        row.addStretch()
        rescan = QPushButton(icon("view-refresh"), "Rescan")
        rescan.clicked.connect(self.rescan)
        row.addWidget(rescan)
        v.addLayout(row)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(lambda *_: self.update_state())
        v.addWidget(self.list, 1)
        self.mount = QCheckBox("Mount it now")
        self.mount.setChecked(True)
        self.fstab = QCheckBox("Mount automatically at boot")
        self.fstab.setChecked(True)
        self.merge = QCheckBox("Show the pool as one drive in file managers")
        self.merge.setChecked(True)
        v.addWidget(self.mount)
        v.addWidget(with_info(self.fstab, "fstab", stretch=True))
        v.addWidget(with_info(self.merge, "filemanager", stretch=True))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.addButton("Import", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setIcon(icon("document-import"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.rescan()

    def scan(self):
        if self.helpers_ok:
            rc, out, err = system.run(["pkexec", STATUS_HELPER, "scan"], timeout=60)
            if rc == 0:
                try:
                    # A pool whose drives were all unplugged while mounted is listed too, so it can be unmounted.
                    return [p for p in json.loads(out)["pools"] if not p.get("usb_problem") or p.get("stale_mount")]
                except (ValueError, KeyError):
                    pass
        res = []
        for pid, e in system.detect_pools(system.lsblk_all()).items():
            md = e.get("md") or {}
            fs_uuid = pid if e["type"] == "btrfs" else md.get("fs_uuid")
            res.append({"type": e["type"], "id": pid, "label": e["label"], "total_devices": None,
                        "some_missing": False, "level": md.get("level"),
                        "mounted_at": system.mounted_target(fs_uuid),
                        "mountpoint": system.fstab_has(fs_uuid) or f"/mnt/{e['label'] or pid[:8]}",
                        "devices": [{"slot": None, "size": int(d.get("size") or 0), "path": d["path"],
                                     "missing": False, "sub": system.udev_props(d["path"]).get("ID_FS_UUID_SUB")}
                                    for d in e["disks"]]})
        return res

    def rescan(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            found = self.scan()
        finally:
            QApplication.restoreOverrideCursor()
        self.list.clear()
        for p in found:
            present = [d for d in p["devices"] if not d["missing"]]
            total = p.get("total_devices") or len(present)
            known = p["id"] in self.store.pools()
            kind = "btrfs" if p["type"] == "btrfs" else f"mdadm {(p.get('level') or '').upper()}"
            if p.get("stale_mount"):
                state = (f"still mounted at {p['mounted_at']}, but its drives were unplugged: import it, then "
                         "unmount or remount it")
            elif p.get("mounted_at"):
                state = f"mounted at {p['mounted_at']}"
            else:
                state = f"not mounted (would mount at {p['mountpoint']})"
            text = (f"{p['label'] or '(no name)'}  ·  {kind}  ·  {len(present)} of {total} drives present  ·  "
                    f"{human(sum(d['size'] or 0 for d in present))} raw  ·  {state}\n    {p['id']}"
                    + ("   (already in your list)" if known else ""))
            it = QListWidgetItem(icon("drive-multidisk", "drive-removable-media-usb"), text)
            it.setData(Qt.ItemDataRole.UserRole, p)
            if known:
                it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(it)
        if not found:
            it = QListWidgetItem("No pools found. Plug in the pool's drives and press Rescan.")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(it)
        self.update_state()

    def selected(self):
        it = self.list.currentItem()
        if it and it.flags() & Qt.ItemFlag.ItemIsEnabled:
            return it.data(Qt.ItemDataRole.UserRole)
        return None

    def update_state(self):
        p = self.selected()
        self.ok.setEnabled(bool(p))
        mounted = bool(p and p.get("mounted_at"))
        self.mount.setEnabled(bool(p) and not mounted)
        if p and p.get("some_missing") and not mounted:
            self.mount.setText("Mount it now in degraded mode (some drives are missing)")
        else:
            self.mount.setText("Already mounted" if mounted else "Mount it now")
        fs_uuid = (p or {}).get("fs_uuid") or ((p or {}).get("id") if (p or {}).get("type") == "btrfs" else None)
        stale = bool(p and p.get("stale_mount"))      # nothing to set up until its drives are back
        self.fstab.setEnabled(bool(p) and not stale and not system.fstab_has(fs_uuid))
        self.merge.setEnabled(bool(p) and not stale
                              and not os.path.exists(f"/etc/udev/rules.d/90-usbpool-{p['id']}.rules") if p else False)


# ----------------------------------------------------------------------------- help windows

class GlossaryDialog(QDialog):
    def __init__(self, parent, start=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} — Glossary")
        self.resize(820, 520)
        v = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…")
        self.search.setClearButtonEnabled(True)
        v.addWidget(self.search)
        split = QSplitter()
        self.list = QListWidget()
        self.body = QTextBrowser()
        split.addWidget(self.list)
        split.addWidget(self.body)
        split.setSizes([260, 560])
        v.addWidget(split, 1)
        for key, (title, _) in sorted(glossary.G.items(), key=lambda kv: kv[1][0].lower()):
            it = QListWidgetItem(title)
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.list.addItem(it)
        self.list.currentItemChanged.connect(self.show_item)
        self.search.textChanged.connect(self.filter)
        self.list.setCurrentRow(0)
        if start:
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.ItemDataRole.UserRole) == start:
                    self.list.setCurrentRow(i)

    def show_item(self, it, _prev=None):
        if it:
            key = it.data(Qt.ItemDataRole.UserRole)
            self.body.setHtml(f"<h3>{glossary.title(key)}</h3><p>{glossary.text(key)}</p>")

    def filter(self, text):
        t = text.lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            key = it.data(Qt.ItemDataRole.UserRole)
            it.setHidden(bool(t) and t not in (glossary.title(key) + " " + glossary.text(key)).lower())


def about(parent):
    from PySide6.QtWidgets import QMessageBox
    QMessageBox.about(
        parent, f"About {APP_NAME}",
        f"<h3>{APP_NAME} {VERSION}</h3>"
        "<p>Pool USB sticks, SSDs and hard drives into one redundant drive with btrfs or mdadm, and keep an eye on "
        "their health.</p>"
        "<p>Written by Pie1-2 together with <b>Claude</b> (Anthropic's AI assistant).</p>"
        f"<p>License: GNU GPL v3 or later.<br><a href='{REPO_URL}'>{REPO_URL}</a></p>"
        "<p>usbpool erases drives when you ask it to. Keep backups of anything important — "
        "redundancy is not a backup.</p>")


def report_bug():
    QDesktopServices.openUrl(QUrl(REPO_URL + "/issues/new"))


# ----------------------------------------------------------------------------- diagnostics

UUID_RX = re.compile(r"\b[0-9a-fA-F]{8}[-:][0-9a-fA-F]{4,8}[-:][0-9a-fA-F]{4,8}[-:][0-9a-fA-F]{4,8}(?:[-:][0-9a-fA-F]{12})?\b")


class Masker:
    """Replaces serials and UUIDs with stable placeholders, so reports can be shared publicly."""

    def __init__(self):
        self.map = {}

    def _sub(self, value, prefix):
        if value not in self.map:
            self.map[value] = f"<{prefix}{len([k for k in self.map.values() if k.startswith('<' + prefix)]) + 1}>"
        return self.map[value]

    def __call__(self, text, serials=()):
        for s in sorted({s for s in serials if s and len(s) >= 4}, key=len, reverse=True):
            text = text.replace(s, self._sub(s, "serial"))
        # USB bridges announce a serial of their own in the kernel log, which lsblk and udev do not report.
        text = re.sub(r"(SerialNumber: )(?!<serial)(\S.*)", lambda m: m[1] + self._sub(m[2].strip(), "serial"), text)
        return UUID_RX.sub(lambda m: self._sub(m.group(0).lower().replace(":", "-"), "uuid"), text)


def diagnostics(pools_models):
    mask = Masker()
    blk = system.lsblk_all()
    serials = [n.get("serial") for d in blk for n in system.walk(d)]
    serials += [system.udev_props(d["path"]).get("ID_SERIAL_SHORT") for d in blk if d.get("tran") == "usb"]
    out = [f"{APP_NAME} {VERSION} diagnostics", ""]
    osr = dict(line.split("=", 1) for line in (system.read("/etc/os-release", "") or "").splitlines() if "=" in line)
    try:
        import PySide6
        pyside = PySide6.__version__
    except Exception:  # noqa: BLE001
        pyside = "?"
    out += [f"OS: {osr.get('PRETTY_NAME', '?').strip(chr(34))}", f"Kernel: {platform.release()}",
            f"Python: {platform.python_version()}  PySide6: {pyside}",
            "Tools: " + ", ".join(f"{t}={'yes' if system.have(t) else 'no'}" for t in
                                  ("btrfs", "mdadm", "mkfs.ext4", "mkfs.xfs", "udisksctl", "lsusb")), ""]
    for title, cmd in (("lsusb -t", ["lsusb", "-t"]),
                       ("lsblk", ["lsblk", "-o", "NAME,TYPE,TRAN,RM,ROTA,SIZE,MODEL,SERIAL,FSTYPE,UUID,MOUNTPOINTS"]),
                       ("btrfs filesystem show", ["btrfs", "filesystem", "show"])):
        rc, so, se = system.run(cmd)
        out += [f"## {title}", (so or se).rstrip(), ""]
    out += ["## /proc/mdstat", (system.read("/proc/mdstat", "") or "(none)"), ""]
    for p in pools_models:
        out += [f"## pool {p['label']} ({p['type']}, {p['level']})", f"state: {p['title']}"]
        for sev, text, _ in p["issues"]:
            out.append(f"  [{sev}] {text}")
        for m in p["members"]:
            u = m.get("usb") or {}
            out.append(f"  {m['name']}: {m.get('class')} {m.get('model', '')} {m.get('path') or 'missing'} "
                       f"usb {u.get('version', '?')} speed {u.get('speed', '?')} driver {u.get('driver', '?')} "
                       f"errors {m.get('errors') or m.get('md_errors')} health {m['health_text']}")
        out.append("  recent kernel events:")
        for e in p["events"][-40:]:
            out.append(f"    {e['ts'][:19]} [{e['sev']}] {e['msg']}")
        out.append("")
    return mask("\n".join(out), serials)


class DiagnosticsDialog(QDialog):
    def __init__(self, parent, text):
        super().__init__(parent)
        self.setWindowTitle("Diagnostics")
        self.resize(900, 640)
        v = QVBoxLayout(self)
        v.addWidget(wrap("System information for a bug report. Serial numbers and UUIDs are replaced by "
                         "placeholders. Please read it before sharing. It has been copied to the clipboard."))
        edit = QPlainTextEdit(text)
        edit.setReadOnly(True)
        v.addWidget(edit, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        b_issue = bb.addButton("Open the issue page", QDialogButtonBox.ButtonRole.ActionRole)
        b_issue.clicked.connect(report_bug)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        QGuiApplication.clipboard().setText(text)
