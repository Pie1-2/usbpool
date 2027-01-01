# SPDX-License-Identifier: GPL-3.0-or-later
"""Glossary: the single source for info-icon popups, tooltips and the Help → Glossary window."""

G = {
    # --- pool types
    "type.btrfs": ("btrfs pool",
        "One <b>btrfs</b> filesystem spread over all drives. Every block carries a <b>checksum</b>, so silent "
        "corruption (common on cheap flash) is detected, and with a redundant profile repaired from a good copy. "
        "Drives may have <b>different sizes</b>, and you can add or replace drives while the pool is in use. "
        "Linux-only."),
    "type.mdadm": ("mdadm pool",
        "Classic Linux <b>software RAID</b> (md) with a normal filesystem (ext4 or xfs) on top. Widely known and "
        "battle-tested, supports RAID5/6 parity safely. It has <b>no checksums</b>: it can tell that copies "
        "differ (a check reports mismatches) but not which one is right. All drives are used up to the size of "
        "the smallest one."),
    # --- btrfs profiles
    "btrfs.raid1": ("2 copies (RAID1)",
        "Every 1 GiB chunk is stored on <b>2 different drives</b>. btrfs rotates which drives get each chunk, so "
        "no drive is a dedicated 'mirror'. Survives losing <b>any 1 drive</b>. Usable space ≈ half of the total "
        "(less if one drive is much bigger than the rest)."),
    "btrfs.raid1c3": ("3 copies (RAID1C3)",
        "Every chunk is stored on <b>3 different drives</b>. Survives losing <b>any 2 drives</b>. Usable space ≈ "
        "a third of the total. Needs 3+ drives and Linux 5.5 or newer to read."),
    "btrfs.raid1c4": ("4 copies (RAID1C4)",
        "Every chunk on <b>4 different drives</b>; survives losing any 3. Usable ≈ a quarter of the total."),
    "btrfs.raid10": ("Mirrored stripes (RAID10)",
        "Data is striped over drive pairs and each stripe is mirrored. Faster than RAID1 for big files, "
        "survives losing <b>1 drive</b> (sometimes more, but don't count on it). Usable ≈ half."),
    "btrfs.single": ("No redundancy (single)",
        "Drives are simply added up: usable space = total size. Each chunk lives on <b>one</b> drive, so "
        "<b>losing any drive loses the files on it</b>. Metadata is still kept in 2+ copies, so the pool's "
        "structure survives and you can see which files were lost."),
    "btrfs.raid0": ("No redundancy, striped (RAID0)",
        "Data is split across all drives for speed. Usable = total. <b>Losing any drive loses (almost) "
        "everything</b>, because nearly every file has pieces on every drive."),
    "btrfs.raid56": ("btrfs RAID5/RAID6 (experimental)",
        "Parity instead of full copies, so more usable space. The btrfs developers still describe RAID5/6 as "
        "<b>not ready for important data</b> (the 'write hole' after a crash or power loss, slow repairs). "
        "Prefer RAID1/RAID1C3, or an mdadm pool if you want parity."),
    # --- md levels
    "md.raid1": ("Mirror (RAID1)",
        "Every drive holds a <b>complete copy</b> of everything. With N drives it survives losing N−1. "
        "Usable space = the smallest drive."),
    "md.raid5": ("Single parity (RAID5)",
        "Data is striped across the drives plus one <b>parity</b> block per stripe. The parity <b>rotates</b> "
        "over all drives, so there is no dedicated parity drive. Survives losing <b>1 drive</b>. "
        "Usable = (N−1) × smallest drive. Rebuilds read every remaining drive completely."),
    "md.raid6": ("Double parity (RAID6)",
        "Like RAID5 but with two independent parity blocks (P and Q) per stripe, both rotating. Survives losing "
        "<b>any 2 drives</b>. Usable = (N−2) × smallest drive."),
    "md.raid10": ("Mirrored stripes (RAID10)",
        "Drives work in mirrored pairs and data is striped over the pairs. Survives losing 1 drive (more if "
        "they are in different pairs). Usable = half."),
    "fs.ext4": ("ext4", "The standard Linux filesystem. Robust, can be grown and shrunk. Name up to 16 characters."),
    "fs.xfs": ("xfs", "Fast with large files and big pools. Can be grown but <b>never shrunk</b>. Name up to 12 characters."),
    "md.bitmap": ("Write-intent bitmap",
        "mdadm remembers which areas were being written. If a USB drive drops out for a moment and comes back, "
        "only those areas are resynced (seconds) instead of the whole drive (hours). usbpool always enables it."),
    # --- concepts
    "parity": ("Parity",
        "Extra data computed from the other blocks of a stripe (like a checksum you can rebuild from). If one "
        "block is lost, it is recalculated from the rest plus the parity."),
    "layout": ("Where the copies are",
        "No drive is a parity or mirror drive in these pools: copies and parity are spread over all drives. "
        "This view shows which drives share copies, so you can see what a single failure affects."),
    "metadata": ("Metadata",
        "The filesystem's own bookkeeping (folders, file names, where data lives). Small, but losing it means "
        "losing the pool, so usbpool keeps at least as many copies of it as of your data."),
    "chunks": ("Chunks",
        "btrfs hands out space in chunks (usually 1 GiB for data). Each chunk gets its copies on different drives."),
    "allocated": ("Allocated vs. used",
        "<b>Allocated</b> space is reserved for chunks; <b>used</b> is what files actually occupy inside them. "
        "A new pool allocates a little up front, so allocated can be larger than used."),
    "capacity": ("Usable space",
        "How much you can store after redundancy. With mixed drive sizes this is an estimate; btrfs reports the "
        "exact free space once the pool is mounted."),
    "health": ("Health",
        "Healthy: all drives present, no errors. Needs attention: something worth looking at. "
        "Degraded: a drive is missing or failed, redundancy is reduced — replace or reconnect it soon."),
    "degraded": ("Degraded mode",
        "Running with a drive missing. Your data is still there (if the redundancy allowed it), but a "
        "<b>further failure may lose data</b>. Mount degraded only to rescue or to replace the missing drive."),
    "scrub": ("Scrub (btrfs)",
        "Reads every block on every drive, checks it against its checksum and <b>repairs bad copies from a "
        "good one</b>. Run it now and then (e.g. monthly) and after any USB trouble. The pool stays usable, "
        "but <b>keep all drives plugged in until it has finished</b>: the pool cannot be unmounted while it "
        "runs, so Unmount and Eject stop it first. It shows as a blue bar, in the status badge and in the "
        "window title, and a message appears when it has ended."),
    "md.check": ("Check (mdadm)",
        "Reads all drives and compares copies/parity. Reports a <b>mismatch count</b>; it cannot know which "
        "side is right. <b>Repair</b> rewrites mismatches from the first copy/parity."),
    "rebalance": ("Rebalance (btrfs)",
        "Rewrites chunks. <b>Restore redundancy</b> converts chunks that were written without enough copies "
        "(e.g. while degraded) back to the pool's level — quick. <b>Full rebalance</b> spreads everything "
        "evenly, e.g. after adding a drive — slow on USB."),
    "md.reshape": ("Reshape (mdadm)",
        "Changing the number of drives restripes the whole array in the background. It can take many hours on "
        "USB; keep all drives connected and powered. Afterwards, grow the filesystem to use the new space."),
    "grow_fs": ("Grow filesystem",
        "After an mdadm array gets bigger, the filesystem on it must be enlarged once to use the new space."),
    "errors": ("Error counters",
        "Counted by the kernel and kept across reboots. <b>write/read/flush</b>: the drive failed an I/O "
        "request (bad flash, loose cable, power). <b>corrupt</b>: data came back but did not match its "
        "checksum. <b>gen</b>: a drive returned stale data (it missed writes). Any non-zero value deserves a "
        "scrub; growing values mean the drive or its connection is failing. The counters <b>keep old errors "
        "until you reset them</b>: a drive that was unplugged while the pool was in use counts every write it "
        "missed. After a scrub has repaired that, usbpool offers to reset them, so new errors stand out. "
        "Kernel messages logged before the reset then no longer count against the drive's health either; "
        "they stay listed under Kernel events."),
    "remount": ("Remount (drive plugged in again)",
        "A drive that was unplugged while the pool was mounted cannot rejoin it while it stays mounted, not "
        "even in the same port. Remount unmounts the pool and mounts it again so it uses the drive again, then "
        "starts a scrub that copies over everything the drive missed. A pool whose drives were <b>all</b> "
        "unplugged stays mounted with nothing behind it; unmount or remount it the same way."),
    "md.errors": ("Read errors (mdadm)",
        "Read errors corrected by mdadm on this drive. A few can happen; a growing number means the drive is "
        "failing."),
    "kernel_log": ("Kernel log",
        "Messages from the last 7 days about this drive or its USB port: disconnects, resets, I/O errors. USB "
        "resets usually mean a weak cable, port, hub or power supply rather than a dying drive. Only "
        "messages since the last boot affect the drive's health; the Kernel events tab also lists the earlier ones."),
    "usb.speed": ("USB speed",
        "The speed the drive negotiated. A USB 3 drive showing <b>480 Mb/s</b> is running at USB 2 speed — try "
        "a blue/USB 3 port, another cable, or plugging it in directly instead of through a hub."),
    "usb.shared": ("Shared USB bus",
        "Drives on the same USB 2.0 bus share about 35–40 MB/s between them. Spreading drives over different "
        "ports/controllers makes the pool faster, especially for rebuilds."),
    "usb.hub": ("Drives behind one hub",
        "If the hub loses power or resets, all its drives drop out at once — possibly more than the pool can "
        "survive. Prefer a powered hub, or spread drives over several ports."),
    "usb.driver": ("UAS / usb-storage",
        "<b>uas</b> is the fast USB storage protocol; <b>usb-storage</b> is the older one. Some cheap USB-SATA "
        "bridges misbehave with uas (resets, aborts). If the kernel log shows uas errors, see "
        "'USB bridge quirks' in the README."),
    "drive.class": ("Drive type",
        "USB stick, USB SSD or USB hard drive, detected from what the drive reports. Hard drives get more time "
        "to spin up at boot."),
    "fstab": ("Mount at boot",
        "Adds the pool to /etc/fstab with 'nofail', so it mounts at startup when its drives are present and "
        "boot never waits for missing drives (10 s, 30 s for hard drives)."),
    "filemanager": ("Show as one drive",
        "Hides the individual drives of the pool in Dolphin, Nautilus and other file managers (through a udev "
        "rule), so the pool appears as a single drive with its own name."),
    "ownership": ("Take ownership",
        "Makes you the owner of the pool's top folder so you can create files there and usbpool can keep the "
        "drive names on the pool itself."),
    "forget": ("Forget pool",
        "Removes the pool from this list only. Nothing on the drives changes; Import brings it back. If the "
        "pool is mounted, you can unmount it at the same time; otherwise it stays mounted but is no longer shown."),
    "destroy": ("Destroy pool",
        "Erases the pool from all of its connected drives so they can be reused. All files in it are lost. Other "
        "partitions on those drives, if any, are kept."),
    "eject": ("Eject",
        "Unmounts the pool, stops it (mdadm), and powers the drives off so they can be unplugged safely."),
    "protect": ("Never offer this drive",
        "Puts the drive on a protected list (by its model and serial). usbpool will never offer it for a pool "
        "and refuses to erase it. Good for backup drives."),
    "replace": ("Replace",
        "Copies everything that belongs on a drive onto a new one while the pool stays usable, then swaps them. "
        "The new drive must be at least as large. If a missing drive turns up again after it was replaced, do not "
        "leave it plugged in: <b>erase</b> it first, because it still carries the pool's id."),
    "add": ("Add drive",
        "Grows the pool with another drive. btrfs uses it right away (optionally rebalancing); mdadm adds it "
        "and reshapes the array, then the filesystem is grown."),
    "compression": ("Compression",
        "btrfs pools use zstd level 1 compression: fewer bytes written to slow flash, usually faster overall."),
    "mountpoint": ("Mount folder",
        "Where the pool appears in your file system, normally /mnt/<pool name>."),
    "id": ("Pool id",
        "The UUID that identifies the pool on every one of its drives, on any computer."),
}


def title(key):
    return G.get(key, (key, ""))[0]


def text(key):
    return G.get(key, ("", ""))[1]


def tooltip(key):
    t, body = G.get(key, (key, ""))
    return f"<b>{t}</b><br>{body}" if body else t
