# SPDX-License-Identifier: GPL-3.0-or-later
"""What each pool type and redundancy level means: limits, capacity math, layout diagrams."""

GIB = 1 << 30

# Common keys: name, short, min (drives), failures (drives that may fail), kind, help (glossary key)
BTRFS = {
    "raid1":   dict(name="2 copies (RAID1)", short="RAID1", min=2, failures=1, kind="mirror", copies=2,
                    help="btrfs.raid1", recommended=True),
    "raid1c3": dict(name="3 copies (RAID1C3)", short="RAID1C3", min=3, failures=2, kind="mirror", copies=3,
                    help="btrfs.raid1c3"),
    "raid1c4": dict(name="4 copies (RAID1C4)", short="RAID1C4", min=4, failures=3, kind="mirror", copies=4,
                    help="btrfs.raid1c4"),
    "raid10":  dict(name="Mirrored stripes (RAID10)", short="RAID10", min=4, failures=1, kind="raid10", copies=2,
                    help="btrfs.raid10"),
    "single":  dict(name="No redundancy, just add up (single)", short="single", min=1, failures=0, kind="single",
                    help="btrfs.single"),
    "raid0":   dict(name="No redundancy, striped (RAID0)", short="RAID0", min=2, failures=0, kind="stripe",
                    help="btrfs.raid0"),
    "raid5":   dict(name="Single parity (RAID5) – experimental", short="RAID5", min=3, failures=1, kind="parity",
                    parity=1, help="btrfs.raid56", experimental=True),
    "raid6":   dict(name="Double parity (RAID6) – experimental", short="RAID6", min=4, failures=2, kind="parity",
                    parity=2, help="btrfs.raid56", experimental=True),
}
MDADM = {
    "raid1":  dict(name="Mirror (RAID1)", short="RAID1", min=2, failures=None, kind="md-mirror", help="md.raid1",
                   recommended=True),
    "raid5":  dict(name="Single parity (RAID5)", short="RAID5", min=3, failures=1, kind="parity", parity=1,
                   help="md.raid5"),
    "raid6":  dict(name="Double parity (RAID6)", short="RAID6", min=4, failures=2, kind="parity", parity=2,
                   help="md.raid6"),
    "raid10": dict(name="Mirrored stripes (RAID10)", short="RAID10", min=4, failures=1, kind="raid10",
                   help="md.raid10"),
}
MD_FILESYSTEMS = {"ext4": ("mkfs.ext4", 16, "fs.ext4"), "xfs": ("mkfs.xfs", 12, "fs.xfs")}
COPIES = {"single": 1, "dup": 1, "raid0": 1, "raid5": 1, "raid6": 1, "raid1": 2, "raid10": 2,
          "raid1c3": 3, "raid1c4": 4}


def levels(pool_type):
    return BTRFS if pool_type == "btrfs" else MDADM


def failures_survived(pool_type, level, n):
    info = levels(pool_type).get(level) or {}
    if pool_type == "mdadm" and level == "raid1":
        return max(0, n - 1)
    return info.get("failures", 0) or 0


def btrfs_metadata_for(data, n):
    """Metadata at least as safe as the data, never weaker than RAID1, RAID1C3 when 3+ drives."""
    if n <= 1:
        return "dup"
    want = max(failures_survived("btrfs", data, n) + 1, 3 if n >= 3 else 2)
    want = min(want, n, 4)
    return {2: "raid1", 3: "raid1c3", 4: "raid1c4"}[want]


def usable(pool_type, level, sizes):
    """Estimated usable bytes for these drive sizes."""
    sizes = [int(s or 0) for s in sizes if s]
    if not sizes:
        return 0
    n = len(sizes)
    if pool_type == "mdadm":
        m = min(sizes)
        if n < MDADM[level]["min"]:
            return 0
        return {"raid1": m, "raid5": (n - 1) * m, "raid6": (n - 2) * m, "raid10": n * m // 2}[level]
    return _btrfs_sim(sizes, level)


def _btrfs_sim(sizes, level):
    """1 GiB-granular imitation of btrfs' allocator (it always uses the drives with most free space)."""
    info = BTRFS[level]
    free = [s // GIB for s in sizes]
    total = 0
    while True:
        avail = sorted((i for i, f in enumerate(free) if f >= 1), key=lambda i: -free[i])
        kind = info["kind"]
        if kind == "single":
            if not avail:
                break
            take, gain = avail[:1], 1
        elif kind == "mirror":
            c = info["copies"]
            if len(avail) < c:
                break
            take, gain = avail[:c], 1
        elif kind == "stripe":
            if len(avail) < 1:
                break
            take, gain = avail, len(avail)
        elif kind == "raid10":
            k = len(avail) // 2 * 2
            if k < 2:
                break
            take, gain = avail[:k], k // 2
        else:  # parity
            p = info["parity"]
            if len(avail) < p + 1:
                break
            take, gain = avail, len(avail) - p
        for i in take:
            free[i] -= 1
        total += gain
    return total * GIB


def mixed_sizes_warning(pool_type, sizes):
    sizes = [s for s in sizes if s]
    if pool_type == "mdadm" and sizes and max(sizes) > min(sizes) * 1.05:
        return ("mdadm uses the same amount of space on every drive, so the larger drives will have "
                f"{_h(max(sizes) - min(sizes))} unused.")
    return None


def _h(n):
    from .system import human
    return human(n)


def diagram(pool_type, level, n, rows=4):
    """Grid of (label, kind) per drive column showing where data, copies and parity go.

    kind: data | copy | parity | empty
    """
    n = max(1, n)
    grid = [[("", "empty") for _ in range(n)] for _ in range(rows)]
    info = levels(pool_type).get(level, {})
    kind = info.get("kind")
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if kind == "md-mirror":
        for r in range(rows):
            for c in range(n):
                grid[r][c] = (letters[r], "data" if c == 0 else "copy")
    elif kind == "mirror":
        copies = min(info["copies"], n)
        row_fill = [0] * n
        for i in range(rows * n // copies):
            start = (i * copies) % n
            for j in range(copies):
                c = (start + j) % n
                if row_fill[c] < rows:
                    grid[row_fill[c]][c] = (letters[i % 26], "data" if j == 0 else "copy")
                    row_fill[c] += 1
    elif kind == "single":
        for i in range(rows * n):
            grid[i // n][i % n] = (letters[i % 26], "data") if i < rows * n else ("", "empty")
    elif kind == "stripe":
        for r in range(rows):
            for c in range(n):
                grid[r][c] = (f"{letters[r]}{c + 1}", "data")
    elif kind == "raid10":
        pairs = n // 2
        for r in range(rows):
            for p in range(pairs):
                grid[r][2 * p] = (f"{letters[r]}{p + 1}", "data")
                grid[r][2 * p + 1] = (f"{letters[r]}{p + 1}", "copy")
    elif kind == "parity":
        p = info["parity"]
        for r in range(rows):
            par_cols = [((n - 1 - r) - k) % n for k in range(p)]
            k = 0
            for c in range(n):
                if c in par_cols:
                    grid[r][c] = ("P" if par_cols.index(c) == 0 else "Q", "parity")
                else:
                    k += 1
                    grid[r][c] = (f"{letters[r]}{k}", "data")
    return grid
