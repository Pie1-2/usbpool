# SPDX-License-Identifier: GPL-3.0-or-later
"""Careful /etc/fstab edits: backup, verify, restore on failure."""
import os
import re
import shutil
import time

from .common import capture, die, run

FSTAB = "/etc/fstab"
MARK = "# usbpool pool "
LEGACY_MARKS = ("# usbpool-gui pool", "# USB pool:")


def entries(path=None):
    out = []
    try:
        with open(path or FSTAB) as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 2 and not fields[0].startswith("#"):
                    out.append((fields[0], fields[1]))
    except OSError:
        pass
    return out


def target(spec):
    return next((t for src, t in entries() if src == spec), None)


def taken_targets():
    return {t for _, t in entries()}


def _write(lines):
    backup = f"{FSTAB}.bak-usbpool-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(FSTAB, backup)
    print(f"Backup of fstab: {backup}", flush=True)
    tmp = FSTAB + ".usbpool-tmp"
    with open(tmp, "w") as f:
        f.writelines(lines)
    shutil.copymode(FSTAB, tmp)
    os.replace(tmp, FSTAB)
    rc, out, err = capture("findmnt", "--verify", "--tab-file", FSTAB)
    if re.search(r"\b[1-9]\d* (parse )?errors?\b", out + err):
        shutil.copy2(backup, FSTAB)
        die("the fstab check failed, so the backup was restored:\n" + out + err)
    run("systemctl", "daemon-reload", check=False)


def add(spec, mnt, fstype, opts, label, timeout_s=10):
    if target(spec):
        print(f"fstab already has an entry for this pool ({target(spec)}).", flush=True)
        return
    if not re.fullmatch(r"/[\w./-]+", mnt) or not re.fullmatch(r"[\w=:,.-]+", opts):
        die("unsupported mountpoint or options for fstab")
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
        if fields and fields[0] == spec:
            removed += 1
            while keep and keep[-1].lstrip().startswith((MARK,) + LEGACY_MARKS):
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
