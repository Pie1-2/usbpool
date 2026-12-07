# SPDX-License-Identifier: GPL-3.0-or-later
"""udev rules that make a pool show up as one drive in file managers (udisks: Dolphin, Nautilus...)."""
import os
import re

from .common import LABEL_RE, UUID_RE, die, run

UDEV_DIR = "/etc/udev/rules.d"
ICON = "drive-multidisk"


def rule_path(pool_id):
    return f"{UDEV_DIR}/90-usbpool-{pool_id}.rules"


def _safe_name(label):
    return label if LABEL_RE.fullmatch(label or "") else "usbpool"


def btrfs_rule(pool_id, label, shown_sub):
    """Hide every drive of a btrfs pool except one member (matched by its device UUID)."""
    if not UUID_RE.fullmatch(pool_id) or not UUID_RE.fullmatch(shown_sub or ""):
        die("invalid ids for the file-manager rule")
    name = _safe_name(label)
    return (f"# usbpool: show btrfs pool '{name}' as a single drive in file managers.\n"
            f"# All drives of the pool are hidden from udisks except member {shown_sub}.\n"
            f'SUBSYSTEM=="block", ENV{{ID_FS_UUID}}=="{pool_id}", ENV{{UDISKS_IGNORE}}="1"\n'
            f'SUBSYSTEM=="block", ENV{{ID_FS_UUID}}=="{pool_id}", ENV{{ID_FS_UUID_SUB}}=="{shown_sub}", '
            f'ENV{{UDISKS_IGNORE}}="0", ENV{{UDISKS_NAME}}="{name}", ENV{{UDISKS_ICON_NAME}}="{ICON}"\n')


def mdadm_rule(pool_id, label, md_uuid_colon):
    """Hide the member drives of an md array; name the assembled array device."""
    if not UUID_RE.fullmatch(pool_id) or not re.fullmatch(r"[0-9a-f]{8}(:[0-9a-f]{8}){3}", md_uuid_colon):
        die("invalid ids for the file-manager rule")
    name = _safe_name(label)
    return (f"# usbpool: show mdadm pool '{name}' as a single drive in file managers.\n"
            f'SUBSYSTEM=="block", ENV{{ID_FS_TYPE}}=="linux_raid_member", ENV{{ID_FS_UUID}}=="{pool_id}", '
            f'ENV{{UDISKS_IGNORE}}="1"\n'
            f'SUBSYSTEM=="block", KERNEL=="md*", ENV{{MD_UUID}}=="{md_uuid_colon}", '
            f'ENV{{UDISKS_NAME}}="{name}", ENV{{UDISKS_ICON_NAME}}="{ICON}"\n')


def install(pool_id, text):
    os.makedirs(UDEV_DIR, exist_ok=True)
    path = rule_path(pool_id)
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.chmod(path + ".tmp", 0o644)
    os.replace(path + ".tmp", path)
    print(f"Wrote {path}", flush=True)
    apply()


def remove(pool_id):
    path = rule_path(pool_id)
    if os.path.exists(path):
        os.remove(path)
        print(f"Removed {path}", flush=True)
    apply()


def apply():
    run("udevadm", "control", "--reload", check=False)
    run("udevadm", "trigger", "--action=change", "--subsystem-match=block", check=False)
    run("udevadm", "settle", check=False)
