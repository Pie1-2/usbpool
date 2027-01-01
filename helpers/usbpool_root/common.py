# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared root-side basics: settings, running commands, validation."""
import os
import pwd
import re
import subprocess
import sys

CONF = "/etc/usbpool.conf"
ENV = {"PATH": "/usr/bin:/usr/sbin:/bin:/sbin", "LC_ALL": "C"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LABEL_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
KEY_RE = re.compile(r"[A-Za-z0-9_.:+-]{1,160}")

DEFAULTS = {
    "MOUNT_OPTS_BTRFS": "noatime,nosuid,nodev,compress=zstd:1",
    "MOUNT_OPTS": "noatime,nosuid,nodev",
    "PROTECTED": "",
    "ALLOW_LOOP": "no",
}


# A pool can come from someone else's computer. As with any USB drive, programs on it must not get root rights
# and device files on it must not work. Added to the options in the settings file, which install.sh never
# rewrites. Option -> what to write in the settings file to do without it.
SAFE_OPTS = {"nosuid": "suid", "nodev": "dev"}


class Abort(Exception):
    """Raised by die(); dispatchers turn it into an error message and exit code 2."""


def die(msg):
    raise Abort(msg)


def conf_path():
    # A different settings file may be used for the loop-device test suite, but only when
    # root runs the helper directly (never through pkexec, where users could set it).
    alt = os.environ.get("USBPOOL_CONF")
    if alt and os.geteuid() == 0 and "PKEXEC_UID" not in os.environ:
        return alt
    return CONF


def missing_safe_opts(opts):
    """The SAFE_OPTS that a comma-separated option list neither has nor turns off."""
    have = opts.split(",")
    return [o for o, off in SAFE_OPTS.items() if o not in have and off not in have]


def load_conf():
    conf = dict(DEFAULTS)
    try:
        with open(conf_path()) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    conf[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    for k in ("MOUNT_OPTS_BTRFS", "MOUNT_OPTS"):
        if not re.fullmatch(r"[\w=:,.-]+", conf[k]):
            die(f"invalid {k} in {conf_path()}")
        conf[k] = ",".join([conf[k]] + missing_safe_opts(conf[k]))
    if conf["ALLOW_LOOP"] not in ("yes", "no"):
        die(f"invalid ALLOW_LOOP in {conf_path()}")
    conf["PROTECTED_SET"] = {p for p in conf["PROTECTED"].split() if KEY_RE.fullmatch(p)}
    return conf


def set_conf_key(key, value):
    """Rewrite one KEY=value line of the settings file, keeping everything else."""
    path = conf_path()
    try:
        with open(path) as f:
            lines = f.readlines()
    except FileNotFoundError:
        lines = ["# usbpool global settings (read by the root helpers)\n"]
    out, done = [], False
    for line in lines:
        if re.match(rf"\s*{re.escape(key)}\s*=", line):
            if not done:
                out.append(f"{key}={value}\n")
                done = True
            continue
        out.append(line)
    if not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"{key}={value}\n")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.writelines(out)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def capture(*args, timeout=120):
    try:
        p = subprocess.run(args, capture_output=True, text=True, env=ENV, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def run(*args, check=True, input_text=None):
    """Run a command, echoing it and streaming its output to ours."""
    print("$ " + " ".join(args), flush=True)
    try:
        p = subprocess.run(args, text=True, env=ENV, stdout=sys.stdout, stderr=sys.stderr, input=input_text)
    except OSError as e:
        if check:
            die(f"cannot run {args[0]}: {e}")
        return 127
    if check and p.returncode != 0:
        die(f"{args[0]} failed with exit code {p.returncode}")
    return p.returncode


def have(tool):
    return any(os.access(os.path.join(d, tool), os.X_OK) for d in ENV["PATH"].split(":"))


def normal_spec(spec):
    """An fstab source as TAG=value, without the quotes and \\040-style escapes fstab allows."""
    spec = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), spec)
    k, sep, v = spec.partition("=")
    if not sep or spec.startswith("/"):
        return spec
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return f"{k.upper()}={v}"


def check_uuid(u):
    if not UUID_RE.fullmatch(u or ""):
        die(f"invalid pool id: {u!r}")
    return u


def check_label(label, fstype=None):
    if not LABEL_RE.fullmatch(label or ""):
        die("the pool name may only use letters, digits, '-' and '_' (max 32)")
    if fstype == "xfs" and len(label) > 12:
        die("xfs limits the name to 12 characters")
    if fstype == "ext4" and len(label) > 16:
        die("ext4 limits the name to 16 characters")
    return label


def invoking_user():
    uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    if not uid or not uid.isdigit():
        return None
    try:
        return pwd.getpwuid(int(uid))
    except KeyError:
        return None


def chown_to_user(path):
    user = invoking_user()
    if user:
        os.chown(path, user.pw_uid, user.pw_gid)
    return user
