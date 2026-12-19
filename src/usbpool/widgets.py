# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable widgets: info buttons, badges, drive cards, layout diagrams."""
import json

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)

from . import backends, help as glossary
from .model import BAD, OFF, OK, WARN
from .system import CLASS_ICON, CLASS_TEXT, USB_SPEED_TEXT, human

SEV_COLOR = {OK: "#2e9d57", WARN: "#c98410", BAD: "#d23f3f", OFF: "#7d838c"}
COLORS = [("Pink", "#e8559b"), ("Green", "#3aa655"), ("Blue", "#3b7ddd"), ("Yellow", "#e0b020"),
          ("Orange", "#ee7f2d"), ("Purple", "#8e5cd9"), ("Red", "#d64545"), ("Teal", "#1fa5a0"),
          ("Brown", "#9a6a3a"), ("Grey", "#8a8f98")]


def icon(name, fallback=None):
    ic = QIcon.fromTheme(name)
    if ic.isNull() and fallback:
        ic = QIcon.fromTheme(fallback)
    return ic


# ----------------------------------------------------------------------------- info buttons

class InfoPopup(QFrame):
    def __init__(self, key, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        t = QLabel(f"<b>{glossary.title(key)}</b>")
        body = QLabel(glossary.text(key))
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setFixedWidth(380)
        v.addWidget(t)
        v.addWidget(body)


class InfoButton(QToolButton):
    """Small ⓘ button: glossary text on hover, a popup on click."""

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        ic = icon("help-about-symbolic", "dialog-information")
        if ic.isNull():
            self.setText("ⓘ")
        else:
            self.setIcon(ic)
        self.setIconSize(QSize(14, 14))
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.setToolTip(glossary.tooltip(key))
        self.setAccessibleName(f"About {glossary.title(key)}")
        self.clicked.connect(self.show_popup)

    def show_popup(self):
        pop = InfoPopup(self.key, self)
        pop.adjustSize()
        pos = self.mapToGlobal(QPoint(0, self.height()))
        pop.move(pos)
        pop.show()


def with_info(widget_or_text, key, stretch=False):
    """A label (or widget) followed by an ⓘ button."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(2)
    if isinstance(widget_or_text, str):
        widget_or_text = QLabel(widget_or_text)
    h.addWidget(widget_or_text)
    h.addWidget(InfoButton(key))
    if stretch:
        h.addStretch()
    return w


def tip(widget, key_or_text):
    """Tooltip + status tip from the glossary (or plain text)."""
    text = glossary.tooltip(key_or_text) if key_or_text in glossary.G else key_or_text
    widget.setToolTip(text)
    if hasattr(widget, "setStatusTip"):
        widget.setStatusTip(glossary.title(key_or_text) if key_or_text in glossary.G else key_or_text)
    return widget


# ----------------------------------------------------------------------------- small pieces

def badge(text="", sev=OFF):
    lbl = QLabel()
    set_badge(lbl, text, sev)
    return lbl


def set_badge(lbl, text, sev):
    lbl.setText(text)
    lbl.setStyleSheet(f"background:{SEV_COLOR[sev]}; color:white; border-radius:9px; padding:2px 10px; "
                      "font-weight:600;")


def dot(color, size=14):
    lbl = QLabel()
    lbl.setFixedSize(size, size)
    lbl.setStyleSheet(f"background:{color}; border-radius:{size // 2}px;")
    return lbl


def dot_icon(color, size=12):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(0, 0, size, size)
    p.end()
    return QIcon(pm)


def color_combo(current=None):
    cb = QComboBox()
    for name, hexcol in COLORS:
        cb.addItem(dot_icon(hexcol, 14), name, hexcol)
    if current:
        i = cb.findData(current)
        if i >= 0:
            cb.setCurrentIndex(i)
    return cb


def bar(height=10):
    b = QProgressBar()
    b.setRange(0, 1000)
    b.setTextVisible(False)
    b.setFixedHeight(height)
    return b


def wrap(text="", style=""):
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    if style:
        lbl.setStyleSheet(style)
    return lbl


def card_style(widget, name, border="palette(mid)"):
    widget.setObjectName(name)
    widget.setStyleSheet(f"#{name} {{ border: 1px solid {border}; border-radius: 10px; background: palette(base); }}")


# ----------------------------------------------------------------------------- drive card

class DriveCard(QFrame):
    renameRequested = Signal(object)
    replaceRequested = Signal(object)

    def __init__(self, pool_type):
        super().__init__()
        self.pool_type = pool_type
        self.member = None
        card_style(self, "card")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(6)
        head = QHBoxLayout()
        self.cls_icon = QLabel()
        self.dot = dot("#888")
        self.name = QLabel()
        f = self.name.font()
        f.setPointSizeF(f.pointSizeF() * 1.25)
        f.setBold(True)
        self.name.setFont(f)
        self.badge = badge()
        head.addWidget(self.cls_icon)
        head.addWidget(self.dot)
        head.addWidget(self.name)
        head.addStretch()
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addLayout(head)
        self.sub = QLabel()
        self.sub.setStyleSheet("color: palette(placeholder-text);")
        self.sub.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sub.setWordWrap(True)
        v.addWidget(self.sub)
        self.alloc = bar()
        v.addWidget(self.alloc)
        self.alloc_lbl = QLabel()
        v.addWidget(self.alloc_lbl)
        # A grid, not a QFormLayout: QFormLayout does not grow a row for a label that wraps, which cut text off.
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        self.f_role, self.f_dev, self.f_usb, self.f_err, self.f_ev = (QLabel() for _ in range(5))
        role_key = "layout" if pool_type == "btrfs" else "parity"
        rows = ((with_info("Holds:" if pool_type == "btrfs" else "Role:", role_key), self.f_role),
                (QLabel("Device:"), self.f_dev),
                (with_info("USB:", "usb.speed"), self.f_usb),
                (with_info("Errors:", "errors" if pool_type == "btrfs" else "md.errors"), self.f_err),
                (with_info("Kernel log:", "kernel_log"), self.f_ev))
        row_h = max(label.sizeHint().height() for label, _ in rows)     # rows with an ⓘ are the tallest
        for r, (label, value) in enumerate(rows):
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            value.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
            for w in (label, value):              # same height and baseline for every label/value pair
                w.setMinimumHeight(row_h)
                if isinstance(w, QLabel):
                    w.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(label, r, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, r, 1)
        v.addLayout(grid)
        btns = QHBoxLayout()
        self.b_rename = tip(QPushButton(icon("edit-rename"), "Rename…"), "Give this drive a name and color. "
                            "Stored on the pool, so it travels with the drives.")
        self.b_replace = tip(QPushButton(icon("view-refresh"), "Replace…"), "replace")
        self.b_rename.clicked.connect(lambda: self.renameRequested.emit(self.member))
        self.b_replace.clicked.connect(lambda: self.replaceRequested.emit(self.member))
        btns.addWidget(self.b_rename)
        btns.addStretch()
        btns.addWidget(self.b_replace)
        v.addLayout(btns)
        self.setMinimumWidth(310)

    def update_member(self, m, pool, can_admin):
        self.member = m
        cls = m.get("class") or "unknown"
        self.cls_icon.setPixmap(icon(CLASS_ICON.get(cls, "drive-harddisk")).pixmap(20, 20))
        self.cls_icon.setToolTip(glossary.tooltip("drive.class").replace("</b><br>", f"</b>: {CLASS_TEXT.get(cls, cls)}<br>", 1))
        self.dot.setStyleSheet(f"background:{m['color']}; border-radius:7px;")
        self.name.setText(m["name"])
        set_badge(self.badge, m["health_text"], m["health"])
        self.badge.setToolTip(glossary.tooltip("health"))
        slot_txt = f"slot {m['slot'] + 1}" if pool["type"] == "mdadm" and m.get("slot") is not None else \
            (f"pool ID {m['slot']}" if m.get("slot") is not None else None)
        if m.get("missing"):
            self.sub.setText(f"{slot_txt or 'Drive'}: " + (f"plugged in again as {m['back']}, not in use yet"
                                                            if m.get("back") else "not connected"))
        else:
            self.sub.setText("  ·  ".join(x for x in (CLASS_TEXT.get(cls), m.get("model"),
                                                      f"S/N {m['serial']}" if m.get("serial") else None) if x))
        size, used = m.get("size"), m.get("used")
        if size and used is not None:
            self.alloc.setValue(min(1000, int(1000 * used / size)))
            self.alloc_lbl.setText(f"{human(used)} allocated of {human(size)}")
            self.alloc_lbl.setToolTip(glossary.tooltip("allocated"))
        else:
            self.alloc.setValue(0)
            self.alloc_lbl.setText(f"Size {human(size)}" if size else "Size unknown")
        if pool["type"] == "btrfs":
            h = m.get("holds")
            self.f_role.setText(" · ".join(f"{human(h[k])} {k}" for k in ("data", "metadata") if h.get(k))
                                or "nothing yet" if h else "–")
        else:
            st = (m.get("md_state") or "").replace("in_sync", "in sync").replace("_", " ")
            self.f_role.setText(f"{slot_txt or '–'} · {st or '–'} · holds data and parity/copies in turn"
                                if pool.get("level") in ("raid5", "raid6") else f"{slot_txt or '–'} · {st or '–'}")
        self.f_dev.setText(" · ".join(x for x in (m.get("path") or "–", slot_txt) if x))
        u = m.get("usb") or {}
        if u.get("bus"):
            speed = u.get("speed") or "?"
            self.f_usb.setText(f"{USB_SPEED_TEXT.get(speed, speed + ' Mb/s')} · port {u['bus']}-{u['port']}"
                               + (f" · {u['driver']}" if u.get("driver") else ""))
            self.f_usb.setToolTip(glossary.tooltip("usb.driver") if u.get("driver") else "")
        else:
            self.f_usb.setText("–")
        if pool["type"] == "btrfs":
            e = m.get("errors")
            if e is None:
                self.f_err.setText("shown while mounted")
                self.f_err.setToolTip("")
            else:
                parts = [("write", "write_errs"), ("read", "read_errs"), ("flush", "flush_errs"),
                         ("corrupt", "corruption_errs"), ("gen", "generation_errs")]
                bad = [f"{n} {e.get(k, 0)}" for n, k in parts if e.get(k, 0)]
                self.f_err.setText(f"<span style='color:{SEV_COLOR[BAD]}; font-weight:600'>{', '.join(bad)}</span>"
                                   if bad else "none")
                self.f_err.setToolTip("  ".join(f"{n}: {e.get(k, 0)}" for n, k in parts))
        else:
            n = m.get("md_errors")
            self.f_err.setText("shown while running" if n is None else "none" if n == 0 else
                               f"<span style='color:{SEV_COLOR[WARN]}; font-weight:600'>{n} corrected read "
                               f"error{'s' if n != 1 else ''}</span>")
        ev = []
        if m.get("ev_bad"):
            ev.append(f"{m['ev_bad']} error{'s' if m['ev_bad'] > 1 else ''}")
        if m.get("ev_warn"):
            ev.append(f"{m['ev_warn']} warning{'s' if m['ev_warn'] > 1 else ''}")
        self.f_ev.setText((", ".join(ev) or "quiet") + " " + m.get("ev_since", "since boot")
                          + (f" ({m['ev_earlier']} earlier)" if m.get("ev_earlier") else ""))
        self.b_rename.setEnabled(bool(m.get("sub") or m.get("serial")))
        live = pool["mounted"] or pool.get("md_open")
        busy = pool.get("activity")
        self.b_replace.setEnabled(bool(live and can_admin and not busy and (m.get("slot") is not None or m.get("path"))))
        self.b_replace.setToolTip(f"Wait until this finishes: {busy[0]}" if busy else glossary.tooltip("replace"))
        card_style(self, "card", SEV_COLOR[m["health"]] if m["health"] in (BAD, WARN) else "palette(mid)")


class AddCard(QToolButton):
    def __init__(self):
        super().__init__()
        self.setText("Add drive…")
        self.setIcon(icon("list-add"))
        self.setIconSize(QSize(40, 40))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setMinimumSize(310, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("QToolButton { border: 2px dashed palette(mid); border-radius: 10px; }"
                           "QToolButton:hover { border-color: palette(highlight); }")
        tip(self, "add")


# ----------------------------------------------------------------------------- layout views

class LayoutDiagram(QWidget):
    """Painted grid: one column per drive, showing which blocks hold data, copies or parity."""
    KIND_COLOR = {"data": "#3b7ddd", "copy": "#8fb6ee", "parity": "#ee7f2d", "empty": None}

    def __init__(self):
        super().__init__()
        self.grid, self.heads = [], []
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_layout(self, pool_type, level, drives):
        """drives: list of (name, color)."""
        self.heads = drives or [(f"Drive {i + 1}", "#8a8f98") for i in range(2)]
        self.grid = backends.diagram(pool_type, level, len(self.heads))
        self.setFixedHeight(28 + 24 * len(self.grid) + 26)
        self.update()

    def paintEvent(self, _ev):
        if not self.grid:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self.heads)
        colw = min(120, (self.width() - 8) / max(1, n))
        x0 = 4
        pal = self.palette()
        txt = pal.color(QPalette.ColorRole.WindowText)
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * 0.9)
        p.setFont(f)
        for c, (name, color) in enumerate(self.heads):
            x = x0 + c * colw
            p.setBrush(QColor(color))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(x + 4, 7, 10, 10))
            p.setPen(txt)
            p.drawText(QRectF(x + 18, 2, colw - 20, 20), Qt.AlignmentFlag.AlignVCenter, name)
            for r, (label, kind) in enumerate(g[c] for g in self.grid):
                y = 26 + r * 24
                rect = QRectF(x + 2, y, colw - 6, 20)
                col = self.KIND_COLOR.get(kind)
                if col:
                    p.setBrush(QColor(col))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawRoundedRect(rect, 4, 4)
                    p.setPen(QColor("white") if kind != "copy" else QColor("#1d3557"))
                    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
                else:
                    p.setPen(pal.color(QPalette.ColorRole.Mid))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRoundedRect(rect, 4, 4)
        y = 28 + 24 * len(self.grid)
        x = x0
        for kind, label in (("data", "data"), ("copy", "copy of data"), ("parity", "parity")):
            if not any(k == kind for row in self.grid for _, k in row):
                continue
            p.setBrush(QColor(self.KIND_COLOR[kind]))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x, y + 4, 14, 12), 3, 3)
            p.setPen(txt)
            p.drawText(QRectF(x + 18, y, 120, 20), Qt.AlignmentFlag.AlignVCenter, label)
            x += 120
        p.end()


class CopyLayout(QFrame):
    """'Where the copies are': real chunk map for btrfs, the level's pattern for mdadm."""

    def __init__(self):
        super().__init__()
        card_style(self, "layout")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 10)
        head = QHBoxLayout()
        head.addWidget(with_info("<b>Where the copies are</b>", "layout"))
        head.addStretch()
        self.toggle = QToolButton()
        self.toggle.setText("Hide")
        self.toggle.setAutoRaise(True)
        self.toggle.clicked.connect(self.flip)
        head.addWidget(self.toggle)
        v.addLayout(head)
        self.body = QWidget()
        bv = QVBoxLayout(self.body)
        bv.setContentsMargins(0, 0, 0, 0)
        self.expl = wrap("", "color: palette(placeholder-text);")
        bv.addWidget(self.expl)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(4)
        bv.addLayout(self.grid)
        self.diagram = LayoutDiagram()
        bv.addWidget(self.diagram)
        v.addWidget(self.body)
        self.sig = None

    def flip(self):
        self.body.setVisible(not self.body.isVisible())
        self.toggle.setText("Hide" if self.body.isVisible() else "Show")

    def update_pool(self, pool):
        members = pool["members"]
        names = [(m["name"], m["color"]) for m in members]
        f = pool["failures"]
        lay = pool.get("layout")
        sig = json.dumps([pool["type"], pool["level"], names, lay], sort_keys=True, default=str)
        if sig == self.sig:
            return
        self.sig = sig
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        survive = f"any {f} drive{'s' if f != 1 else ''} can fail without losing data" if f else \
            "<b>no drive may fail</b> without losing data"
        if pool["type"] == "btrfs":
            copies = backends.COPIES.get(pool["level"], 1)
            self.expl.setText(
                "There are no dedicated parity or mirror drives. btrfs cuts the pool into chunks"
                + (f" and stores each one {copies} times, each copy on a different drive" if copies > 1 else "")
                + f", rotating which drives are used, so {survive}. "
                + ("Each row is a group of drives that shares chunks (allocated space):" if lay else ""))
            self.diagram.setVisible(not lay)
            if not lay:
                self.diagram.set_layout("btrfs", pool["level"], names)
                return
            by_slot = {m.get("slot"): m for m in members}
            biggest = max((s["data"] + s["metadata"] + s["system"] for s in lay["sets"]), default=1) or 1
            for r, st in enumerate(lay["sets"]):
                who = QWidget()
                hl = QHBoxLayout(who)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setSpacing(5)
                for i, slot in enumerate(st["slots"]):
                    mm = by_slot.get(slot, {"name": f"Drive {slot}", "color": "#8a8f98"})
                    if i:
                        hl.addWidget(QLabel("+"))
                    hl.addWidget(dot(mm["color"], 10))
                    hl.addWidget(QLabel(mm["name"]))
                hl.addStretch()
                b = bar()
                b.setValue(int(1000 * (st["data"] + st["metadata"] + st["system"]) / biggest))
                self.grid.addWidget(who, r, 0)
                self.grid.addWidget(b, r, 1)
                self.grid.addWidget(QLabel("  ·  ".join(f"{human(st[k])} {k}" for k in ("data", "metadata", "system")
                                                        if st[k])), r, 2)
            self.grid.setColumnStretch(1, 1)
        else:
            lvl = pool["level"]
            what = {"raid1": "Every drive holds a complete copy of everything.",
                    "raid5": "Each stripe has one parity block (P), and the parity rotates over all drives, so "
                             "there is no dedicated parity drive.",
                    "raid6": "Each stripe has two parity blocks (P and Q) that rotate over all drives.",
                    "raid10": "Drives work in mirrored pairs; data is striped over the pairs."}.get(lvl, "")
            self.expl.setText(f"{what} So {survive}. The pattern below repeats over the whole array:")
            self.diagram.setVisible(True)
            self.diagram.set_layout("mdadm", lvl, names)
