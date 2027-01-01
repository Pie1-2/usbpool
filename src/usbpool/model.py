# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn raw facts (sysfs, lsblk, helper output) into one view model for any pool type.

Pool model keys: id, type, label, mounted, mnt, fs_uuid, degraded, state, title, issues[(sev, text, action)],
activity (text, pct|None, cancel_cmd|None), activity_kind, busy_text, check_text, capacity/used/free/raw, level, level_text, failures,
layout (btrfs chunk sets) | None, diagram_level, members[...], file manager + fstab info.
"""
import os
import re
import time
from datetime import datetime

from . import backends, system
from .system import human

OK, WARN, BAD, OFF = "ok", "warn", "bad", "off"
SEV_RANK = {OFF: 0, OK: 1, WARN: 2, BAD: 3}


def quick_status(pool_id, ptype, det, total):
    """(severity, text) of a pool in the list that is not the selected one, from what can be read without root.
    det: its entry from detect_pools, or None. total: how many drives it should have, if known."""
    members = {system.udev_props(n["path"]).get("ID_FS_UUID_SUB") or n["path"]      # an old drive that was replaced
               for d in (det or {}).get("disks", []) for n in system.walk(d)         # shares this with the new one
               if n.get("uuid") == pool_id}
    found = len(members)
    md = (det or {}).get("md") or {}
    if ptype == "btrfs":
        L = system.btrfs_local(pool_id)
        mounted = L["open"] and system.mounted_target(pool_id)
        if mounted and L["devinfo"]:
            gone, expected = system.btrfs_missing(pool_id, L["devinfo"])
            if gone >= expected:
                return BAD, "Drives unplugged"
            if gone:
                return BAD, f"{gone} of {expected} drives missing"
            found = expected
    else:
        L = system.md_local(md.get("name"))
        mounted = system.mounted_target(md.get("fs_uuid"))
        if L["open"] and L["degraded"]:
            if L["sync_action"] == "recover":
                return WARN, "Rebuilding"
            return BAD, f"{L['degraded']} of {L['raid_disks']} drives missing"
    drives = f"{found} drive{'s' if found != 1 else ''}"
    if mounted:
        return OK, f"Mounted · {drives}"
    if not det:
        return OFF, "Not connected"
    if total and found < total:
        return BAD, f"{total - found} of {total} drives missing"
    return OFF, f"Not mounted · {drives}"


def gather_local(pool_id, pool_type, detected, P):
    """Cheap, unprivileged facts about one pool."""
    det = detected.get(pool_id) or {}
    if pool_type == "btrfs":
        fs_uuid = pool_id
        L = system.btrfs_local(fs_uuid)
        L["mnt"] = system.mounted_target(fs_uuid)
        # All drives unplugged while mounted: nothing can be read from it, so do not even ask.
        L["stale"] = bool(L["mnt"] and L["devinfo"] and all(d["missing"] for d in L["devinfo"].values()))
        L["usage"] = system.btrfs_usage(L["mnt"]) if L["mnt"] and not L["stale"] else {}
    else:
        md = det.get("md") or {}
        md_name = md.get("name") or (os.path.basename(os.path.realpath(P["md_dev"])) if (P or {}).get("md_dev") else None)
        fs_uuid = md.get("fs_uuid") or (P or {}).get("fs_uuid")
        L = system.md_local(md_name)
        L["md_name"], L["md_path"] = md_name, md.get("path") or (P or {}).get("md_dev")
        L["level_hint"] = md.get("level") or L.get("level")
        L["fstype"] = md.get("fstype") or (P or {}).get("fstype")
        L["mnt"] = system.mounted_target(fs_uuid)
        L["usage"] = system.statvfs_usage(L["mnt"]) if L["mnt"] else None
    L["fs_uuid"] = fs_uuid
    L["mounted"] = L["mnt"] is not None
    L["options"] = ""
    if L["mounted"]:
        rc, out, _ = system.run(["findmnt", "-n", "-o", "OPTIONS", "--mountpoint", L["mnt"]])
        L["options"] = out.strip()
    L["degraded_mount"] = "degraded" in L["options"].split(",")
    return L


def _describe(m, real, disks, sizes):
    m["dev"] = os.path.basename(real)
    m["path"] = real
    m["full_size"] = sizes.get(real)
    d = disks.get(real) or {}
    m["serial"] = d.get("serial")
    m["model"] = system.disk_title(d) if d else ""
    m["class"] = system.drive_class(d) if d else "unknown"
    m["usb"] = system.usb_info(m["dev"]) if d.get("type") != "loop" else {}
    u = m["usb"]
    m["port_id"] = f"{u['bus']}-{u['port']}" if u.get("bus") else None
    if not m.get("sub"):
        m["sub"] = system.udev_props(real).get("ID_FS_UUID_SUB")


def build(pool_id, store, L, P, events, blk, detected, helpers_ok):
    rec = store.pool(pool_id)
    ptype = rec.get("type") or (P or {}).get("type") or "btrfs"
    disks = {}
    for d in blk:
        if d.get("type") in ("disk", "loop"):
            disks[d["path"]] = d
    dev_sizes = {n["path"]: int(n.get("size") or 0) for d in blk for n in system.walk(d)}
    old_drives = [x for x in (P or {}).get("leftovers") or [] if x["disk"] in disks]
    members = {}

    # ------------------------------------------------------------ members from the helper (root) view
    for d in (P or {}).get("devices") or []:
        key = f"s{d['slot']}" if d.get("slot") is not None else f"p{d.get('path')}"
        m = {"key": key, "slot": d.get("slot"), "size": d.get("size"), "used": d.get("used"),
             "missing": d.get("missing"), "sub": d.get("sub"), "md_state": d.get("state")}
        if d.get("path") and not d.get("missing"):
            _describe(m, os.path.realpath(d["path"]), disks, dev_sizes)
        members[key] = m
    # ------------------------------------------------------------ fallback: what lsblk shows
    unmapped = False
    if not members:
        meta = store.meta(pool_id)
        by_sub = {v: k for k, v in meta["slots"].items()}
        for d in (detected.get(pool_id) or {}).get("disks", []):
            m = {"key": f"b{d['name']}", "slot": None, "size": int(d.get("size") or 0), "used": None,
                 "missing": False}
            _describe(m, d["path"], disks, dev_sizes)
            slot = by_sub.get(m.get("sub"))
            if slot is not None and str(slot).isdigit():
                m["slot"], m["key"] = int(slot), f"s{slot}"
            else:
                unmapped = True
            members[m["key"]] = m

    # ------------------------------------------------------------ live per-member state from sysfs
    if ptype == "btrfs":
        for devid, di in (L.get("devinfo") or {}).items():
            if f"s{devid}" not in members and unmapped and not di["missing"]:
                continue        # present, but we cannot tell which drive it is without the helper
            m = members.setdefault(f"s{devid}", {"key": f"s{devid}", "slot": devid})
            m["errors"] = di["errors"]
            m["missing"] = m.get("missing") or di["missing"]
        lay = (P or {}).get("layout") or {}
        for m in members.values():
            h = (lay.get("per_dev") or {}).get(str(m.get("slot")))
            m["holds"] = h
    elif L.get("array_state") != "inactive":        # in an array that does not run, every drive counts as a spare
        live = L.get("members") or {}
        for m in members.values():
            st = live.get(m.get("dev") or "")
            if st:
                m["md_state"] = st["state"]
                m["md_errors"] = st["errors"]

    total = (P or {}).get("total_devices") or store.meta(pool_id).get("total_devices")
    if (P or {}).get("total_devices"):
        store.meta(pool_id)["total_devices"] = P["total_devices"]

    extra = _plugged_back(ptype, pool_id, store, L, members, detected, {x["path"] for x in old_drives})

    # ------------------------------------------------------------ events, names, health
    our_devs = {m["dev"] for m in members.values() if m.get("dev")}
    our_ports = {m["port_id"] for m in members.values() if m.get("port_id")}
    md_name = L.get("md_name")
    pool_events = [e for e in events if e["devs"] & our_devs or e["ports"] & our_ports
                   or e["fsdev"] & our_devs or (md_name and md_name in e["fsdev"])]
    # Resetting the error counters means "dealt with": what the kernel logged before no longer counts either.
    reset = store.meta(pool_id).get("errors_reset") or 0
    since = "since the counters were reset" if reset > system.boot_time() else "since boot"
    serials = [m.get("serial") for m in members.values() if m.get("serial")]
    for i, m in enumerate(sorted(members.values(), key=lambda x: (x.get("slot") is None, x.get("slot") or 0))):
        store.remember(pool_id, m.get("sub"), m.get("serial"), m.get("slot"))
        cfg = store.drive(pool_id, m.get("sub"), m.get("serial"), m.get("slot"))
        known = store.suggestion(m.get("serial")) if not cfg and m.get("sub") else {}
        if known.get("name") and serials.count(m["serial"]) == 1:
            # The name this drive had before, e.g. in this pool before it was forgotten and imported again.
            store.set_drive(pool_id, m["sub"], m["serial"], known["name"], known.get("color") or "#8a8f98")
            cfg = known
        m["name"] = cfg.get("name") or f"Drive {(m['slot'] + (1 if ptype == 'mdadm' else 0)) if m.get('slot') is not None else i + 1}"
        m["color"] = cfg.get("color") or "#8a8f98"
        mine = [e for e in pool_events if (m.get("dev") and m["dev"] in e["devs"])
                or (m.get("port_id") and m["port_id"] in e["ports"])]
        # Health only looks at this boot, so a problem that was fixed does not linger for a week.
        old = [e["earlier"] or _event_time(e) <= reset for e in mine]
        m["ev_bad"] = sum(1 for e, o in zip(mine, old, strict=True) if e["sev"] == BAD and not o)
        m["ev_warn"] = sum(1 for e, o in zip(mine, old, strict=True) if e["sev"] == WARN and not o)
        m["ev_earlier"] = sum(1 for e, o in zip(mine, old, strict=True) if e["sev"] in (BAD, WARN) and o)
        m["ev_since"] = since
        m["health"], m["health_text"] = member_health(
            ptype, m, L["mounted"] or (L.get("open") and L.get("array_state") != "inactive"))
    member_list = sorted(members.values(), key=lambda x: (x.get("slot") is None, x.get("slot") or 0, x["key"]))
    for e in pool_events:
        names = [m["name"] for m in member_list if (m.get("dev") and m["dev"] in e["devs"])
                 or (m.get("port_id") and m["port_id"] in e["ports"])]
        e["drive"] = ", ".join(names) if names else "pool"

    # ------------------------------------------------------------ level / redundancy
    level = None
    if ptype == "btrfs":
        prof = store.profiles(pool_id)
        lp = L.get("profiles") or {}
        if not prof.get("data") and lp.get("data"):
            best = lambda ps: max((p for p in ps if p in backends.COPIES), key=lambda p: (backends.COPIES[p], p != "single"), default=None)  # noqa: E731
            prof = {"data": best(lp["data"]) or "raid1", "metadata": best(lp.get("metadata", [])) or "raid1"}
            store.set_profiles(pool_id, prof)
        level = prof.get("data") or "raid1"
        meta_level = prof.get("metadata") or "raid1"
    else:
        level = ((P or {}).get("level") or L.get("level_hint") or "raid1").lower()
        meta_level = None
    n_present = len([m for m in member_list if not m.get("missing")])
    stale = bool(member_list) and L["mounted"] and n_present == 0
    n_total = max(total or 0, len(member_list))
    failures = backends.failures_survived(ptype, level, n_total)
    info = backends.levels(ptype).get(level, {})
    level_text = info.get("name", level.upper())

    pool = {"id": pool_id, "type": ptype, "label": store.label(pool_id), "mounted": L["mounted"],
            "mnt": L["mnt"] or (P or {}).get("mountpoint") or system.fstab_has(L["fs_uuid"]),
            "fs_uuid": L["fs_uuid"], "degraded": L["degraded_mount"], "issues": [], "activity": None,
            "activity_kind": None, "stale": stale,
            "check_text": "", "check_running": False, "level": level, "meta_level": meta_level,
            "level_text": level_text, "failures": failures, "events": pool_events, "members": member_list,
            "layout": None, "writable": None, "n_present": n_present, "n_total": n_total, "old_drives": old_drives,
            "fstab": system.fstab_has(L["fs_uuid"]), "md_open": L.get("open") if ptype == "mdadm" else None,
            "fstype": L.get("fstype") if ptype == "mdadm" else "btrfs"}
    issues = pool["issues"]

    def issue(sev, text, action=None):
        issues.append((sev, text, action))

    if not helpers_ok:
        issue(WARN, "The helper tools are not installed, so some details are hidden and actions are disabled. "
                    "Run install.sh.")
    if (P or {}).get("usb_problem") and (P or {}).get("found"):
        issue(BAD, f"usbpool will not manage this pool: {P['usb_problem']}.")

    # ------------------------------------------------------------ capacity
    sizes = [m.get("size") for m in member_list if not m.get("missing")]
    if ptype == "btrfs" and L["mounted"]:
        u = L.get("usage") or {}
        free, used = u.get("Free (estimated)"), L.get("data_used")
        pool.update(used=used, free=free, raw=u.get("Device size"),
                    capacity=(used or 0) + (free or 0) if free is not None else None, exact=True)
    elif ptype == "mdadm" and L["mounted"] and L.get("usage"):
        u = L["usage"]
        pool.update(used=u["used"], free=u["free"], capacity=u["total"], raw=sum(s or 0 for s in sizes), exact=True)
    else:
        full = list(sizes)
        if ptype == "mdadm" and sizes:      # a missing member still has its share of the array
            full += [min(sizes)] * max(0, n_total - len(sizes))
        cap = backends.usable(ptype, level, full)
        used = (P or {}).get("fs_used")
        pool.update(capacity=cap or None, used=used, free=(cap - used) if cap and used is not None else None,
                    raw=sum(s or 0 for s in sizes) or None, exact=False)

    # ------------------------------------------------------------ type-specific checks
    if ptype == "btrfs":
        _btrfs_checks(pool, store, L, P, issue, meta_level)
    else:
        _md_checks(pool, store, L, P, issue)

    # ------------------------------------------------------------ missing / degraded
    missing = [m for m in member_list if m.get("missing")]
    back = [m for m in missing if m.get("back")]
    if not member_list:
        issue(OFF, "None of this pool's drives are connected. Plug them in.")
    elif stale:
        where = f"while it was mounted at {L['mnt']}"
        if back or extra:
            issue(BAD, f"All drives of this pool were unplugged {where}. They are plugged in again, but a mounted "
                       "btrfs pool cannot take drives back. Remount the pool to use them again.",
                  ("Remount", "remount"))
        else:
            issue(BAD, f"All drives of this pool were unplugged {where}, so its files cannot be reached. "
                       "Unmount it, then plug the drives back in and mount it again.", ("Unmount", "umount"))
    elif missing or (total and n_present < total):
        k = max(len(missing), (total or 0) - n_present)
        lost = k > failures
        if L["mounted"] and (back or extra):
            names = [m["name"] for m in back] or ["A drive of this pool"]
            one = len(back) + extra == 1
            issue(BAD, f"{_join(names)} {'is' if one else 'are'} plugged in again, but a mounted btrfs pool cannot "
                       f"take {'a drive' if one else 'drives'} back. Remount the pool; a scrub then copies over "
                       f"what {'it' if one else 'they'} missed in the meantime.", ("Remount", "remount"))
            k -= len(back) + extra
        if k <= 0:
            pass
        elif L["mounted"] or L.get("open"):
            issue(BAD, f"{k} drive{'s are' if k > 1 else ' is'} missing or failed, so the pool has "
                       + ("lost data" if lost else "less redundancy than it should")
                       + ". Reconnect it, or use Replace… on its card.")
        else:
            issue(BAD, f"Only {n_present} of {total or '?'} drives found. Plug in the missing drive"
                       + ("." if lost else ", or use Mount degraded to reach the data."))
    elif L["mounted"] and L["degraded_mount"]:
        issue(WARN, "Mounted in degraded mode although all drives are present. Unmount and mount normally.")
    for m in member_list:
        if m.get("missing"):
            continue
        if ptype == "btrfs" and io_errors(m) and m["health"] in (BAD, WARN):
            _counter_issue(pool, store, m, issue)
        elif m["health"] == BAD:
            issue(BAD, f"{m['name']}: {m['health_text']}. Run a "
                       + ("scrub" if ptype == "btrfs" else "check") + "; if errors keep growing, replace this drive.")
        elif m["health"] == WARN:
            issue(WARN, f"{m['name']}: {m['health_text']}. Check its USB connection (see Kernel events).")

    _old_drives(pool, disks, issue)
    _unused_size(pool, issue)
    _root_programs(pool, L, issue)
    _hardware_tips(pool, issue)
    _file_manager(pool, L, issue)

    if pool["capacity"] and pool.get("free") is not None and pool.get("exact") and pool["free"] < 0.1 * pool["capacity"]:
        issue(WARN, f"Low free space: {human(pool['free'])} left.")
    warn = backends.mixed_sizes_warning(ptype, sizes)
    if warn:
        issue(OFF, warn)

    # ------------------------------------------------------------ overall state
    if not member_list:
        state, title = OFF, "Not connected"
    elif not (L["mounted"] or L.get("open")) and not missing and not (total and n_present < total):
        state, title = OFF, "Not mounted"
    else:
        worst = max((sev for sev, _, _ in issues if sev != OFF), key=SEV_RANK.get, default=OK)
        state = worst
        title = {OK: "Healthy", WARN: "Needs attention", BAD: "Degraded" if missing else "Problem"}[worst]
        if not L["mounted"] and worst == BAD and missing:
            title = "Drives missing"
        if stale:
            title = "Drives unplugged"
    pool["state"], pool["title"] = state, title
    if stale:           # whatever was running died with the drives; only an unmount is possible now
        pool.update(activity=None, activity_kind=None, check_running=False)
    pool["busy_text"] = busy_text(pool["activity"])
    issues.sort(key=lambda i: -SEV_RANK[i[0]])
    return pool


def _event_time(e):
    try:
        return datetime.fromisoformat(e["ts"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return float("inf")         # unknown: treat as new


def io_errors(m):
    e = m.get("errors") or {}
    return sum(e.get(k, 0) for k in ("write_errs", "read_errs", "flush_errs"))


def member_health(ptype, m, live):
    if m.get("missing"):
        return BAD, "Plugged in again: remount the pool" if m.get("back") else "Missing"
    if ptype == "btrfs":
        e = m.get("errors") or {}
        io = io_errors(m)
        corrupt = e.get("corruption_errs", 0) + e.get("generation_errs", 0)
        if io:
            return BAD, f"{io} I/O error{'s' if io != 1 else ''}"
        if corrupt:
            return BAD, "Corruption detected"
    else:
        st = m.get("md_state") or ""
        if "faulty" in st:
            return BAD, "Failed"
        if "spare" in st and "in_sync" not in st:
            return WARN, "Rebuilding / spare"
        if "want_replacement" in st:
            return WARN, "Being replaced"
        if (m.get("md_errors") or 0) > 0:
            return WARN, f"{m['md_errors']} corrected read error{'s' if m['md_errors'] != 1 else ''}"
    if m.get("ev_bad"):
        return WARN, "Kernel reported errors"
    if m.get("ev_warn"):
        return WARN, "USB resets / timeouts"
    if not live:
        return OFF, "Present (not mounted)"
    return OK, "Healthy"


def _join(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def busy_text(activity):
    """Short form of a running activity for the badge and the pool list, e.g. "Scrub running · 42%"."""
    if not activity:
        return ""
    text, pct, _ = activity
    head = text.split(":", 1)[0]
    short = text if head == "Running" else head
    return short + (f" · {pct:.0f}%" if pct is not None else "")


def _plugged_back(ptype, pool_id, store, L, members, detected, old=()):
    """Mark missing members of a mounted btrfs pool whose drive is plugged in again (m["back"] = its path).
    btrfs cannot take such a drive back while mounted; the pool has to be mounted again. Returns how many
    more of the pool's drives are plugged in but could not be matched to a member. old: paths of drives that
    were replaced or removed; they do not belong to the pool any more."""
    if ptype != "btrfs" or not L["mounted"]:
        return 0
    slots = store.meta(pool_id)["slots"]
    present = {m.get("sub") for m in members.values() if not m.get("missing")}
    plugged = {}
    for d in (detected.get(pool_id) or {}).get("disks", []):
        for n in system.walk(d):
            if n.get("fstype") == "btrfs" and n.get("uuid") == pool_id and n["path"] not in old:
                sub = system.udev_props(n["path"]).get("ID_FS_UUID_SUB")
                if sub and sub not in present:
                    plugged[sub] = n["path"]
    for m in members.values():
        sub = m.get("sub") or slots.get(str(m.get("slot")))
        if m.get("missing") and sub in plugged:
            m["back"] = plugged.pop(sub)
    return len(plugged)


def scrub_record(pool):
    """Each drive's I/O error count, noted when usbpool starts a scrub (see _counter_issue)."""
    return {"since": time.time(), "io": {str(m["slot"]): io_errors(m) for m in pool["members"]
                                         if m.get("slot") is not None}}


def _counter_issue(pool, store, m, issue):
    """btrfs keeps I/O error counts until they are reset, also across reboots: tell old ones from new ones.

    Errors are old if they were counted before a scrub started, that scrub finished without errors it could not
    repair, and none were added since. A scrub only repairs what went wrong before it started, so the counts
    noted when it finishes are no proof: a drive pulled in the middle of it counted its errors meanwhile.
    """
    io = io_errors(m)
    rec = store.meta(pool["id"]).get("scrub_io") or {}
    before = (rec.get("io") or {}).get(str(m.get("slot")))
    clean_since = pool.get("clean_scrub_started")
    if before is not None and clean_since and clean_since >= rec.get("since", 0) - 60 and io <= before:
        m["health"], m["health_text"] = WARN, f"{io} old I/O error{'s' if io != 1 else ''}"
        issue(WARN, f"{m['name']}: {io} I/O error{'s' if io != 1 else ''} counted, but none since the last scrub, "
                    "which finished without errors it could not repair. These are most likely from a time the drive "
                    "was unplugged or badly connected. Reset the counters so that new errors stand out.",
              ("Reset counters", "reset_stats"))
        return
    issue(BAD, f"{m['name']}: {m['health_text']}. The counters also keep old errors (for example from a time the "
               "drive was unplugged) until they are reset. Run a scrub: it repairs what the drive missed. If it "
               "finishes without errors it could not repair, reset the counters; if errors then come back, check "
               "the drive's connection or replace it.",
          None if pool["check_running"] else ("Scrub now", "check"))


def _btrfs_checks(pool, store, L, P, issue, meta_level):
    lp = L.get("profiles") or {}
    if L["mounted"] and not pool["stale"]:
        pool["writable"] = store.sync_file(pool["id"], L["mnt"])
        pool["profiles_text"] = "  ·  ".join(f"{k.capitalize()}: {', '.join(p.upper() for p in v) or '–'}"
                                             for k, v in lp.items())
        expected = {"data": pool["level"], "metadata": meta_level, "system": meta_level}
        odd = sorted({p for k, v in lp.items() for p in v if p != expected[k]})
        if odd:
            issue(WARN, f"Some data is stored as {', '.join(p.upper() for p in odd)} instead of the pool's normal "
                        "layout (usually after running degraded).", ("Restore redundancy", "soft_balance"))
        if pool["writable"] is False:
            issue(OFF, f"Drive names are only saved on this computer because you cannot write to {L['mnt']}.",
                  ("Take ownership", "take_ownership"))
    lay = (P or {}).get("layout") or {}
    if lay.get("sets"):
        pool["layout"] = lay
    sc = (P or {}).get("check")
    if sc:
        f = sc.get("fields", {})
        status = (f.get("Status") or "").lower()
        if sc.get("never"):
            pool["check_text"] = "Never scrubbed."
            issue(OFF, "Tip: run a scrub now and then; it checks every copy and repairs bad ones.",
                  ("Scrub now", "check"))
        else:
            started = f.get("Scrub started", "?")
            summary = f.get("Error summary", "")
            uncorrectable = f.get("Uncorrectable", "")
            if status == "running":
                pool["check_text"] = f"Scrub running, started {started}."
            else:
                pool["check_text"] = (f"Last scrub: {started}, {status or '?'}"
                                      + (f", {f['Duration']}" if f.get("Duration") else "")
                                      + (f": {summary}" if summary else ""))
            clean = "no errors" in summary or uncorrectable == "0"
            if summary and not clean:
                issue(BAD, (f"The last scrub found errors it could not repair: {summary} (uncorrectable: "
                            f"{uncorrectable})") if uncorrectable else f"The last scrub found errors: {summary}")
            elif summary and "no errors" not in summary and status != "running":
                issue(OFF, f"The last scrub found and repaired errors ({summary}); every copy is good again.")
            if status == "finished" and clean:
                try:
                    pool["clean_scrub_started"] = datetime.strptime(" ".join(started.split()),
                                                                    "%a %b %d %H:%M:%S %Y").timestamp()
                except ValueError:
                    pass
            if status in ("aborted", "interrupted"):
                issue(WARN, "The last scrub did not finish.", ("Scrub now", "check"))
            try:
                t = datetime.strptime(" ".join(started.split()), "%a %b %d %H:%M:%S %Y")
                age = (datetime.now() - t).days
                if age > 30 and status != "running":
                    issue(OFF, f"Tip: the last scrub was {age} days ago.", ("Scrub now", "check"))
            except ValueError:
                pass
        if status == "running":
            pool["check_running"] = True
            prog = f.get("Bytes scrubbed", "")
            m = re.search(r"([\d.]+)%", prog)
            eta = f.get("Time left") or f.get("ETA") or ""
            pool["activity"] = ("Scrub running: " + " ".join(x for x in (prog, f"({eta} left)" if eta else "") if x),
                                float(m.group(1)) if m else None, "check-cancel")
            pool["activity_kind"] = "scrub"
    bal = (P or {}).get("balance")
    if bal and bal.get("running"):
        m = re.search(r"(\d+)% left", bal["raw"])
        line = next((ln for ln in bal["raw"].splitlines() if "chunks" in ln), "")
        pool["activity"] = (f"Rebalance running: {line.strip()}", 100 - int(m.group(1)) if m else None, "balance-cancel")
        pool["activity_kind"] = "balance"
    rep = (P or {}).get("replace")
    if rep and "% done" in rep["raw"] and "finished" not in rep["raw"]:
        m = re.search(r"([\d.]+)% done", rep["raw"])
        pool["activity"] = (f"Replacing a drive: {rep['raw'].strip()}", float(m.group(1)) if m else None, None)
        pool["activity_kind"] = "replace"
    op = L.get("exclusive_op", "none")
    if not pool["activity"] and op not in ("none", ""):
        pool["activity"] = (f"Running: {op}", None, None)
        pool["activity_kind"] = "op"


def _md_checks(pool, store, L, P, issue):
    if L["mounted"] and not pool["stale"]:
        pool["writable"] = store.sync_file(pool["id"], L["mnt"])
        if pool["writable"] is False:
            issue(OFF, f"Drive names are only saved on this computer because you cannot write to {L['mnt']}.",
                  ("Take ownership", "take_ownership"))
    pool["profiles_text"] = f"{pool['level_text']} · {pool.get('fstype') or '?'} filesystem · write-intent bitmap"
    if not L.get("open"):
        return
    if L.get("array_state") == "inactive":
        issue(WARN, "The array is assembled but not running, usually because a drive is missing.",
              ("Mount degraded", "mount_degraded"))
    act = L.get("sync_action") or "idle"
    done = L.get("sync_completed") or ""
    pct = None
    m = re.match(r"(\d+)\s*/\s*(\d+)", done)
    if m and int(m.group(2)):
        pct = 100.0 * int(m.group(1)) / int(m.group(2))
    if act != "idle":
        text = {"resync": "Initial sync / resync", "recover": "Rebuilding onto a drive", "check": "Check running",
                "repair": "Repair running", "reshape": "Reshaping (changing the number of drives)"}.get(act, act)
        pool["activity"] = (text + (f": {pct:.1f}%" if pct is not None else ""), pct,
                            "check-cancel" if act in ("check", "repair") else None)
        pool["check_running"] = act in ("check", "repair")
        pool["activity_kind"] = f"md-{act}"
    meta = store.meta(pool["id"])
    last = meta.get("last_check")
    mism = L.get("mismatch_cnt")
    if last:
        pool["check_text"] = (f"Last check started {time.strftime('%a %b %d %H:%M %Y', time.localtime(last))}"
                              + (f" · mismatch count {mism}" if mism is not None else ""))
        if (time.time() - last) > 30 * 86400:
            issue(OFF, "Tip: the last check was more than 30 days ago.", ("Check now", "check"))
    else:
        pool["check_text"] = "No check started from usbpool yet."
        issue(OFF, "Tip: run a check now and then; it reads all drives and compares copies/parity.",
              ("Check now", "check"))
    if mism and mism.isdigit() and int(mism) > 0 and act == "idle" and L.get("last_sync_action") == "check":
        issue(WARN, f"The last check found {mism} sectors whose copies/parity differ.", ("Repair", "repair"))
    if L["mounted"] and L.get("size") and L.get("usage") and L["size"] > L["usage"]["total"] * 1.08 and act == "idle":
        issue(WARN, f"The array has grown to {human(L['size'])} but the filesystem only uses "
                    f"{human(L['usage']['total'])}.", ("Grow filesystem", "grow_fs"))


def _old_drives(pool, disks, issue):
    for x in pool["old_drives"]:
        x["title"] = f"{system.disk_title(disks[x['disk']])} ({x['disk']})"
    if not pool["old_drives"]:
        return
    one = len(pool["old_drives"]) == 1
    text = (f"{_join([x['title'] for x in pool['old_drives']])} {'is an old drive' if one else 'are old drives'} of "
            f"this pool: {'it was' if one else 'they were'} replaced or removed, but still "
            f"{'carries' if one else 'carry'} the pool's id. ")
    button = ("Erase old drive…" if one else "Erase old drives…", "erase_old")
    if pool["type"] == "btrfs":
        issue(WARN, text + f"Linux can confuse {'it' if one else 'them'} with the pool's own drives and then fail to "
                           "mount the pool at boot, or mount it with outdated data. Unplug or erase "
                           f"{'it' if one else 'them'}.", button)
    else:
        issue(OFF, text + f"Erase {'it' if one else 'them'} to use {'it' if one else 'them'} for something else.", button)


def _unused_size(pool, issue):
    """btrfs uses a larger replacement only up to the size of the drive it replaced, until it is told to grow."""
    if pool["type"] != "btrfs" or not pool["mounted"] or pool["stale"] or pool["activity"]:
        return
    present = [m for m in pool["members"] if not m.get("missing") and m.get("size")]
    larger = [m for m in present if (m.get("full_size") or 0) > m["size"] * 1.01]
    now = backends.usable("btrfs", pool["level"], [m["size"] for m in present])
    then = backends.usable("btrfs", pool["level"], [max(m["size"], m.get("full_size") or 0) for m in present])
    if larger and then > now:
        issue(WARN, f"{_join([m['name'] for m in larger])} {'is' if len(larger) == 1 else 'are'} larger than what the "
                    f"pool uses of {'it' if len(larger) == 1 else 'them'}. Using all of it makes room for about "
                    f"{human(then - now)} more.", ("Use full size", "use_full_size"))


def _root_programs(pool, L, issue):
    fstab = system.fstab_opts(pool["fs_uuid"])
    live = L["options"].split(",") if L["mounted"] and L.get("options") and not pool["stale"] else None
    if any(opts is not None and system.missing_safe_opts(opts, pool["type"]) for opts in (fstab, live)):
        issue(WARN, "Programs on this pool could get root rights, for example if the pool was made by someone else. "
                    "Pools set up with usbpool 1.2.0 or older lack the protection that other USB drives have "
                    "(nosuid, nodev).", ("Turn on protection", "secure"))


def _hardware_tips(pool, issue):
    members = [m for m in pool["members"] if not m.get("missing") and m.get("usb")]
    for m in members:
        u = m["usb"]
        try:
            ver = float(u.get("version") or 0)
        except ValueError:
            ver = 0
        if ver >= 3 and u.get("speed") == "480":
            issue(WARN, f"{m['name']} is a USB 3 device running at USB 2 speed (480 Mb/s). Try a USB 3 port, "
                        "another cable, or plugging it in directly.")
    slow = {}
    for m in members:
        if m["usb"].get("speed") in ("480", "12", "1.5"):
            slow.setdefault(m["usb"].get("bus"), []).append(m["name"])
    for bus, names in slow.items():
        if len(names) > 1:
            issue(OFF, f"{', '.join(names)} share USB 2.0 bus {bus}, so they split its ~40 MB/s. "
                       "Other ports may be on a different controller.")
    hubs = {}
    for m in members:
        if m["usb"].get("hub"):
            hubs.setdefault(m["usb"]["hub"], []).append(m["name"])
    for names in hubs.values():
        if len(names) > max(pool["failures"], 0):
            issue(OFF, f"{', '.join(names)} are behind the same USB hub. If it loses power, more drives drop out "
                       "than the pool can survive. Use a powered hub or spread the drives over ports.")


def _file_manager(pool, L, issue):
    text = system.read(f"/etc/udev/rules.d/90-usbpool-{pool['id']}.rules")
    pool["merged"] = text is not None
    pool["merged_sub"] = None
    pool["merge_want"] = None
    if pool["type"] != "btrfs":
        return
    if text:
        m = re.search(r'ID_FS_UUID_SUB\}=="([^"]+)"', text)
        pool["merged_sub"] = m.group(1) if m else ""
    present = [m for m in pool["members"] if not m.get("missing") and m.get("sub")]
    want = None
    if L["mounted"]:
        src = system.mount_source(L["mnt"])
        want = next((m["sub"] for m in present if m.get("path") == src), None)
    if not want and present:
        want = present[0]["sub"]
    pool["merge_want"] = want
    if pool["merged"] and want and pool["merged_sub"] != want:
        issue(WARN, "The file-manager entry points at a drive that is not connected or not the one the pool is "
                    "mounted through, so it may be missing or shown as unmounted.", ("Fix it", "fix_merge"))
