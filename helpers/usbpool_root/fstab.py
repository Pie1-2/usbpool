# SPDX-License-Identifier: GPL-3.0-or-later
"""Careful /etc/fstab edits: backup, verify, restore on failure."""
import os
import re
import shutil
import time
from collections import Counter

from .common import capture, die, normal_spec, run

FSTAB = "/etc/fstab"
MARK = "# usbpool pool "


def entries(path=None):
    out = []
    try:
        with open(path or FSTAB) as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 2 and not fields[0].startswith("#"):
                    out.append((normal_spec(fields[0]), fields[1]))
    except OSError:
        pass
    return out


def target(spec):
    return next((t for src, t in entries() if src == spec), None)


def taken_targets():
    return {t for _, t in entries()}


def _problems():
    """Errors `findmnt --verify` reports for the current fstab, as a Counter of (mountpoint, message)."""
    rc, out, err = capture("findmnt", "--verify", "--tab-file", FSTAB)
    found, where = Counter(), ""
    for line in (out + "\n" + err).splitlines():
        text = line.strip()
        if text.startswith("[E]"):
            found[(where, text)] += 1
        elif re.search(r"parse error at line \d+", text):
            found[("", re.sub(r"line \d+", "line", text))] += 1        # line numbers shift when we edit
        elif text and not line[0].isspace():
            where = text
    return found


def _write(lines):
    before = _problems()        # e.g. another pool that is unplugged right now: not caused by this change
    backup = f"{FSTAB}.bak-usbpool-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(FSTAB, backup)
    print(f"Backup of fstab: {backup}", flush=True)
    tmp = FSTAB + ".usbpool-tmp"
    with open(tmp, "w") as f:
        f.writelines(lines)
    shutil.copymode(FSTAB, tmp)
    os.replace(tmp, FSTAB)
    new = _problems() - before
    if new:
        shutil.copy2(backup, FSTAB)
        die("the fstab check failed, so the backup was restored:\n" + "\n".join(f"{w} {t}".strip() for w, t in new))
    run("systemctl", "daemon-reload", check=False)


def add(spec, mnt, fstype, opts, label, timeout_s=10):
    if target(spec):
        print(f"fstab already has an entry for this pool ({target(spec)}).", flush=True)
        return
    if not re.fullmatch(r"/[\w./-]+", mnt) or not re.fullmatch(r"[\w=:,.-]+", opts):
        die("unsupported mountpoint or options for fstab")
    os.makedirs(mnt, exist_ok=True)         # a missing folder counts as an error in the check below
    with open(FSTAB) as f:
        lines = f.readlines()
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines += ["\n", f"{MARK}'{label}'\n",
              f"{spec}  {mnt}  {fstype}  {opts},nofail,x-systemd.device-timeout={int(timeout_s)}s  0  0\n"]
    _write(lines)
    print(f"Added to fstab: mounts at {mnt} on boot when its drives are present.", flush=True)


def remove(spec):
    with open(FSTAB) as f:
        lines = f.readlines()
    keep, removed = [], 0
    for line in lines:
        fields = line.split()
        if fields and normal_spec(fields[0]) == spec:
            removed += 1
            while keep and keep[-1].lstrip().startswith(MARK):
                keep.pop()
            while keep and not keep[-1].strip():
                keep.pop()
            keep.append("\n")
            continue
        keep.append(line)
    if not removed:
        print("fstab has no entry for this pool.", flush=True)
        return
    while len(keep) > 1 and not keep[-1].strip():
        keep.pop()
    _write(keep)
    print("Removed the pool from fstab.", flush=True)
