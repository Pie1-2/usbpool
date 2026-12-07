# SPDX-License-Identifier: GPL-3.0-or-later
"""Paths and project constants. install.sh rewrites APP_ID/REPO_URL lines when packaging."""
import os

VERSION = "1.0.0"
APP_NAME = "USB Pool"
APP_ID = "io.github.pie1-2.usbpool"          # polkit action prefix; set by install.sh
REPO_URL = "https://github.com/Pie1-2/usbpool"   # set by install.sh / before publishing

HELPER_DIR = os.environ.get("USBPOOL_HELPER_DIR", "/usr/local/libexec/usbpool")
STATUS_HELPER = f"{HELPER_DIR}/usbpool-status"
ADMIN_HELPER = f"{HELPER_DIR}/usbpool-admin"
SYS_CONF = "/etc/usbpool.conf"
CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "usbpool")
USER_CONF = os.path.join(CONFIG_DIR, "config.json")
LEGACY_USER_CONF = os.path.join(os.path.dirname(CONFIG_DIR), "usbpool-gui", "config.json")
POOL_FILE = ".usbpool.json"
UDEV_RULE = "/etc/udev/rules.d/90-usbpool-{id}.rules"
