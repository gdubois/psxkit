"""PSX Mode 2 Form 1 .bin images: ISO9660 listing, unpack and repack.

Sector layout: 24 sync/header + 2048 data + 4 EDC + 172 P + 104 Q = 2352.
Multi-sector extents are interleaved with the sector headers, so they are not
contiguous in the raw file and must be read/written sector by sector.

Guarantees: every sector written here (file data, patched directory records,
volume header) gets its EDC/ECC recomputed, because retail masters carry valid
codes and stale ones from earlier patches break strict loaders. A changed file
that no longer fits its slot is extended into the gap before the next file,
and only relocated to free space past the last file when that gap is full; the
directory record's extent and size (both the LE and the BE copy) are rewritten
to match. Files whose LBA is listed in a `MINT/MOVIE_ID.BIN` table are never
relocated - such games (FF7 startup and movies) resolve those files by absolute
LBA rather than by name - unless the caller opts out with `pin=False`.
"""

import json
import os
import re
import shutil
import struct
import zlib
from typing import BinaryIO

from psxkit import codecs

SEC = 2352
DATA_OFF = 24


def sector(f: BinaryIO, lba: int, size: int = 2048) -> bytes:
    """Raw bytes of sector `lba` (default: the 2048-byte data field)."""
    f.seek(lba * SEC + DATA_OFF)
    return f.read(size)


def extent(f: BinaryIO, lba: int, nbytes: int) -> bytes:
    """Up to `nbytes` raw bytes from the data field of sector `lba`."""
    f.seek(lba * SEC + DATA_OFF)
    return f.read(nbytes)


def read_extent(f: BinaryIO, lba: int, nbytes: int) -> bytes:
    """Contiguous bytes from interleaved MODE2 sectors (multi-sector data is
    NOT contiguous in the raw .bin). Returns short if EOF is hit before
    `nbytes`."""
    n = (nbytes + 2047) // 2048
    f.seek(lba * SEC + DATA_OFF)
    buf = f.read(n * SEC)
    parts, off = [], 0
    for i in range(n):
        if off >= len(buf):
            break
        parts.append(buf[off : off + 2048])
        off += SEC
    return b"".join(parts)[:nbytes]


def listing(path: str) -> list[tuple[str, int, int, int]]:
    """-> list of (path, lba, size, recoff); recoff = byte offset of the dir
    record, so pack can update extents/sizes in place. Dirs carry their
    extent size and record offset too: pack needs them to know which runs
    are occupied.

    Raises:
        ValueError: if `path` has no ISO9660 PVD at LBA 16.
    """
    out: list[tuple[str, int, int, int]] = []
    with open(path, "rb") as f:
        if sector(f, 16, 8)[:7] != b"\x01CD001\x01":
            raise ValueError(f"{path}: no ISO9660 PVD at LBA16")
        pvd = sector(f, 16, 2048)
        dr = pvd[156:190]  # root directory record
        root, rsize = struct.unpack("<II", dr[2:6] + dr[10:14])

        def walk(lba: int, size: int, prefix: str) -> None:
            data = read_extent(f, lba, ((size + 2047) // 2048 + 1) * 2048)
            pos = 0
            while pos < size:
                if pos >= len(data):
                    break  # extent read hit EOF: directory claims more than exists
                ln = data[pos]
                if ln == 0:
                    nxt = (pos // 2048 + 1) * 2048
                    if nxt >= size or not 33 <= data[nxt] <= 250:
                        break  # end padding: directory entries stop here
                    pos = nxt
                    continue
                flags, namelen = data[pos + 25], data[pos + 32]
                if ln < 33 or not 1 <= namelen <= 32 or pos + 33 + namelen > len(data):
                    break
                raw = data[pos + 33 : pos + 33 + namelen]
                if raw in (b"\x00", b"\x01"):
                    pos += ln
                    continue
                if any(c < 0x20 or c > 0x7E for c in raw):
                    break  # junk past the end of the entry list
                name = raw.decode("latin1")
                if not (flags & 2):
                    name = name.split(";")[0]
                flba, fsize = struct.unpack(
                    "<II", data[pos + 2 : pos + 6] + data[pos + 10 : pos + 14]
                )
                p = f"{prefix}/{name}" if prefix else name
                if flags & 2:
                    out.append(
                        (
                            p + "/",
                            flba,
                            fsize,
                            (lba + pos // 2048) * SEC + DATA_OFF + pos % 2048,
                        )
                    )
                    walk(flba, fsize, p)
                else:
                    out.append(
                        (
                            p,
                            flba,
                            fsize,
                            (lba + pos // 2048) * SEC + DATA_OFF + pos % 2048,
                        )
                    )
                pos += ln

        walk(root, max(rsize, 2048), "")
    return out


def scan(path: str) -> dict[tuple[str, int, int], int]:
    """Every ISO dir record found anywhere on the disc (some games scatter them
    outside the directory tree, e.g. WORLD.BIN records).
    -> {(name, lba, size): byte offset of the record}."""
    with open(path, "rb") as f:
        data = f.read()
    out: dict[tuple[str, int, int], int] = {}
    for m in re.finditer(rb"[A-Z0-9._]{2,29};1", data):
        nl = m.end() - m.start()
        pos = m.start() - 33
        if pos < 0 or data[pos + 32] != nl or data[pos + 1] != 0:
            continue
        ln = data[pos]
        if not 33 + nl <= ln <= 250:
            continue
        le_e = struct.unpack("<I", data[pos + 2 : pos + 6])[0]
        be_e = struct.unpack(">I", data[pos + 6 : pos + 10])[0]
        le_s = struct.unpack("<I", data[pos + 10 : pos + 14])[0]
        be_s = struct.unpack(">I", data[pos + 14 : pos + 18])[0]
        if le_e != be_e or le_s != be_s:
            continue
        name = data[m.start() : m.start() + nl - 2].decode("latin1")
        flba, fsize = le_e, le_s
        key = (name, flba, fsize)
        if key not in out and not (data[pos + 25] & 2):
            out[key] = pos
    return out


def _edc_table() -> list[int]:
    """CRC table for the CD-ROM EDC polynomial (reflected 0x8001801B)."""
    t = []
    for i in range(256):
        edc = i
        for _ in range(8):
            edc = (edc >> 1) ^ (0xD8018001 if edc & 1 else 0)
        t.append(edc)
    return t


_EDC = _edc_table()
_ECC_F = [(i << 1) ^ (0x11D if i & 0x80 else 0) for i in range(256)]
_ECC_B = [0] * 256
for _i, _j in enumerate(_ECC_F):
    _ECC_B[_i ^ _j] = _i


def _ecc_block(
    src: bytearray, major_count: int, minor_count: int, major_mult: int, minor_inc: int
) -> bytearray:
    """ecmtools Reed-Solomon block with a zeroed 4-byte address prefix."""
    length = major_count * minor_count
    out = bytearray(major_count * 2)
    for major in range(major_count):
        index = (major >> 1) * major_mult + (major & 1)
        a = b = 0
        for _ in range(minor_count):
            temp = src[index - 4] if index >= 4 else 0
            index += minor_inc
            if index >= length:
                index -= length
            a ^= temp
            b ^= temp
            a = _ECC_F[a]
        a = _ECC_B[_ECC_F[a] ^ b]
        out[major] = a
        out[major + major_count] = a ^ b
    return out


def fixup_sector(sector: bytearray) -> None:
    """Recompute EDC + ECC of one MODE2 Form1 sector in place.
    Geometry verified byte-for-byte against retail sectors (mkpsxiso M2F1:
    EDC over sector[16:2072] @2072; P=172B @2076, Q=104B @2248; address bytes
    excluded from ECC like the original masters).
    Form2-flagged sectors (subheader flag byte18 bit 0x40) are XA/full-payload:
    their "EDC/ECC" region carries live movie/audio bytes - never touch them
    (a full-disc pass over these is what made one game's opening-FMV audio
    click)."""
    if sector[18] & 0x40:
        return
    edc = 0
    for byte in sector[16:2072]:
        edc = (edc >> 8) ^ _EDC[(edc ^ byte) & 0xFF]
    sector[2072:2076] = struct.pack("<I", edc)
    p = _ecc_block(sector[16:], 86, 24, 2, 86)
    sector[2076:2248] = p
    # Q's code words sample the P block, so P must be in place first.
    q = _ecc_block(sector[16:], 52, 43, 86, 88)
    sector[2248:2352] = q


def read_file(f: BinaryIO, lba: int, size: int) -> bytes:
    """Concatenate `size` bytes from interleaved MODE2 sectors starting at
    `lba`.

    Raises:
        EOFError: if the handle ends before `size` bytes are read.
    """
    data = read_extent(f, lba, size)
    if len(data) != size:
        raise EOFError(f"EOF reading lba {lba} size {size}")
    return data


def _stamp_header(sec: bytearray, lba: int) -> None:
    """Sectors created past the old image end carry no header at all; the
    master's are sync + the BCD MSF of lba+150 (Red Book offset). A zero
    header is what made every tail-placed member stall before its load
    (QA v00/v21/v25/v26), so appended space never ships without one."""
    if sec[0] == 0x00 and sec[1] == 0xFF:
        return
    m, rem = divmod(lba + 150, 4500)
    s, fr = divmod(rem, 75)
    bcd = lambda v: ((v // 10) << 4) | (v % 10)
    sec[0:2] = b"\x00\xff"
    sec[12:16] = bytes([0x00, bcd(m), bcd(s), bcd(fr)])
    if sec[16] == 0:  # mode/submode bytes the master fills per region
        sec[16:24] = bytes([0x02, 0, 0, 8, 0, 0, 0, 8])


def write_file(f: BinaryIO, lba: int, data: bytes) -> None:
    """Write `data` over MODE2 sectors from `lba`, zero-padding the last, and
    recompute each touched sector's EDC/ECC (the retail masters carry valid
    codes; upstream patches left stale ones, which breaks strict loaders).
    Sectors with no header of their own get one stamped (see _stamp_header)."""
    for i in range(0, len(data), 2048):
        off = (lba + i // 2048) * SEC
        f.seek(off)
        sec = bytearray(f.read(SEC).ljust(SEC, b"\x00"))
        sec[DATA_OFF : DATA_OFF + 2048] = data[i : i + 2048].ljust(2048, b"\x00")
        _stamp_header(sec, lba + i // 2048)
        fixup_sector(sec)
        f.seek(off)
        f.write(sec)


def _records(binpath: str) -> list[tuple[str, int, int, int]]:
    """Disc file records: the ISO9660 tree plus scattered records found outside
    it, sorted by LBA. Scattered records are nested under the directory of
    their closest name sibling; records overlapping a known extent are
    directory-record copies sitting inside file data, not extra files."""
    entries = [(p, lb, s, r) for p, lb, s, r in listing(binpath) if not p.endswith("/")]
    seen = {p.split("/")[-1].upper() for p, _, _, _ in entries}
    for (name, lba, size), recoff in scan(binpath).items():
        end = lba + (size + 2047) // 2048
        if any(
            lba < b and end > a
            for a, b in [(lb, lb + (s + 2047) // 2048) for _, lb, s, _ in entries]
        ):
            continue
        if name.upper() not in seen:
            # scattered records outside the tree (WORLD.BIN): WM8.TXZ -> WORLD/
            pre, d = max(
                (
                    (
                        os.path.commonprefix([name, r[0].split("/")[-1]]),
                        r[0].rsplit("/", 1)[0],
                    )
                    for r in entries
                    if "/" in r[0]
                ),
                key=lambda t: len(t[0]),
                default=("", ""),
            )
            if len(pre) >= 2:
                name = d + "/" + name
            entries.append((name, lba, size, recoff))
    entries.sort(key=lambda e: e[1])
    return entries


def _slots(entries: list[tuple[str, int, int, int]]) -> dict[str, list[int | None]]:
    """path -> [lba, size, next_lba, recoff], JSON-ready (see `layout`)."""
    return {
        p: [
            lba,
            size,
            entries[i + 1][1] if i + 1 < len(entries) else None,
            recoff,
        ]
        for i, (p, lba, size, recoff) in enumerate(entries)
    }


def layout(binpath: str) -> dict[str, list[int | None]]:
    """Disc slot table, path -> [lba, size, next_lba, recoff]: recoff is the
    byte offset of the ISO dir record, next_lba is the LBA of the file that
    follows it (None for the last), i.e. how far that slot may grow in place.
    This is the table `unpack` writes as `layout.json`.

    Raises:
        ValueError: if `binpath` has no ISO9660 PVD at LBA 16.
    """
    return _slots(_records(binpath))


def unpack(binpath: str, outdir: str) -> int:
    """Extract every disc file under `outdir` and write layout.json; -> count.

    Raises:
        ValueError: if `binpath` has no ISO9660 PVD at LBA 16.
        EOFError: if a file's extent is truncated in the image.
    """
    entries = _records(binpath)
    with open(binpath, "rb") as f:
        for p, lba, size, _ in entries:
            dest = os.path.join(outdir, p)
            os.makedirs(os.path.dirname(dest) or outdir, exist_ok=True)
            with open(dest, "wb") as w:
                w.write(read_file(f, lba, size))
    with open(os.path.join(outdir, "layout.json"), "w") as jf:
        json.dump(_slots(entries), jf)
    return len(entries)


def _fixup_span(f: BinaryIO, off: int, size: int) -> None:
    """Recompute EDC/ECC of every 2352-byte sector touched by an in-place write
    (dir-record fields live inside EDC/ECC-covered payload like file data)."""
    for s in range(off // SEC, (off + size - 1) // SEC + 1):
        start = s * SEC
        f.seek(start)
        sec = bytearray(f.read(SEC))
        fixup_sector(sec)
        f.seek(start)
        f.write(sec)


def _pinned(srcdir: str) -> set[int]:
    """LBAs named by `MINT/MOVIE_ID.BIN` (u32 LBA at the head of each 20-byte
    record): the game opens those files by absolute LBA, never by name."""
    mp = os.path.join(srcdir, "MINT", "MOVIE_ID.BIN")
    if not os.path.exists(mp):
        return set()
    with open(mp, "rb") as g:
        mv = g.read()
    return {struct.unpack_from("<I", mv, i)[0] for i in range(0, len(mv), 20)}


def yamada_sync(outpath: str, base_binpath: str) -> int:
    """Rewrite INIT/YAMADA.BIN's (lba, size) pairs so they track the directory.

    FF7 resolves the files named there by absolute LBA at runtime and ignores
    the ISO directory, so a pack that moves or resizes a member leaves the pair
    stale and the engine keeps loading the old bytes (ffvii-shinra 2026-12-07:
    a relocated BATTLE.X was never loaded because its pair still pointed at the
    vacated slot). Pairs matching no base-directory member are left untouched.
    """
    rows = listing(base_binpath)
    yams = [r for r in rows if r[0].upper() == "INIT/YAMADA.BIN"]
    if not yams:
        return 0
    base = {(lba, size): path for path, lba, size, _ in rows if size}
    moved = {path: (lba, size) for path, lba, size, _ in listing(outpath) if size}
    yba, ysize = yams[0][1], yams[0][2]
    with open(outpath, "r+b") as f:
        data = read_file(f, yba, ysize)
        if not data or len(data) % 8:
            return 0
        pairs = list(struct.unpack(f"<{len(data) // 4}I", data))
        changed = 0
        for k in range(0, len(pairs) - 1, 2):
            cur = (pairs[k], pairs[k + 1])
            path = base.get(cur)
            new = moved.get(path) if path else None
            if new and tuple(new) != cur:
                pairs[k], pairs[k + 1] = new
                changed += 1
        if changed:
            write_file(f, yba, struct.pack(f"<{len(pairs)}I", *pairs))
    return changed


def pack(binpath: str, srcdir: str, outpath: str, pin: bool = True) -> int:
    """Copy `binpath` to `outpath`, rewrite every file changed under `srcdir`
    into its own slot (extending into the gap before the next file), into the
    first free run that holds no file and no directory extent, or into fresh
    space past the last file as a last resort; patching the dir record's
    extent/size, the volume header and INIT/YAMADA.BIN's (lba, size) pairs to
    match; -> rewritten count. A run that holds a directory extent is not
    free: when nothing clean fits, the blocking extent is moved past the last
    file (records and parent record repointed) and the run becomes available.
    Members INIT/YAMADA.BIN lists must not land past the last file (QA v21:
    the engine loads them at the pair's LBA); directory-resolved members
    tail-load fine (v1.4.0 playtest).
    Raises:
        ValueError: if a file that must be relocated is pinned at its LBA, or
        no free run fits it and no dir extent yields one, or it is a member
        INIT/YAMADA.BIN resolves by absolute LBA (the tail is not an option
        for those).
    """
    shutil.copyfile(binpath, outpath)
    with open(os.path.join(srcdir, "layout.json")) as jf:
        slots = json.load(jf)
    order = sorted(slots.items(), key=lambda kv: kv[1][0])
    ent = listing(binpath)
    dirs = [(p, lb, s, r) for p, lb, s, r in ent if p.endswith("/")]
    # SAC-style images carry stale duplicate dir sectors off the walk (ffvii-shinra
    # disc 1: a mid-disc copy the layout recorded, live tree at the disc tail);
    # only the offsets the PVD-rooted walk reaches are the ones the game reads.
    live = {p: r for p, _, _, r in ent}
    occ = [(lb, lb + (s + 2047) // 2048) for _, (lb, s, *_) in order]
    occ += [(lb, lb + (s + 2047) // 2048) for _, lb, s, _ in dirs]
    occ.sort()
    cursor = occ[-1][1] + 1  # one sector past the last file, as before
    # Members INIT/YAMADA.BIN lists are resolved by absolute LBA at runtime: one
    # placed past the last file loads dead (QA v21), so those must stay placeable
    # mid-disc; directory-resolved members tail-load fine (v1.4.0 playtest).
    yams = [r for r in ent if r[0].upper() == "INIT/YAMADA.BIN"]
    yama_paths: set[str] = set()
    if yams:
        with open(binpath, "rb") as yf:
            ydata = read_file(yf, yams[0][1], yams[0][2])
        if ydata and len(ydata) % 8 == 0:
            vals = struct.unpack(f"<{len(ydata) // 4}I", ydata)
            by_pair = {(lb, s): p for p, lb, s, _ in ent if s}
            yama_paths = {
                by_pair[pair]
                for k in range(0, len(vals) - 1, 2)
                for pair in ((vals[k], vals[k + 1]),)
                if pair in by_pair
            }

    def gaps_of(spans: list[tuple[int, int]]) -> list[list[int]]:
        out, prev_end = [], 0
        for i, (a, b) in enumerate(spans):  # the head run holds PVD and dir records
            if i and a > prev_end:
                out.append([prev_end, a])
            prev_end = max(prev_end, b)
        return out

    def slot_room(a: int, b: int, own: tuple[int, int] | None = None) -> int:
        """Largest free run inside [a, b): a directory extent sitting in a
        file's slot makes that slot unsafe to grow into (QA 2026-12-07).
        `own` is the file's own old extent: the rewrite starts over it, so it
        is not an obstacle - counting it sent every same-size rewrite through
        the relocate path, where it evicted dir extents and starved the big
        yamada members (disc 1: WINDOW ate 7 of FIELD/'s 71-sector run)."""
        cur, best = a, 0
        for s, e in sorted(
            x for x in occ if x[0] < b and x[1] > a and x != own
        ):
            best, cur = max(best, s - cur), max(cur, e)
        return max(best, b - cur)

    gaps = gaps_of(occ)
    evicted: set[int] = set()
    off_remap: dict[int, int] = {}  # record offset -> copy in a moved extent
    changed = 0
    movie_lbas = _pinned(srcdir) if pin else set()
    maxend = 0
    with open(outpath, "r+b") as f:

        def evict(i: int) -> None:
            """Move one dir extent past the last file and repoint its record."""
            nonlocal cursor, gaps, maxend
            dp, da, ds, dr = dirs[i]
            span = (ds + 2047) // 2048
            write_file(f, cursor, read_file(f, da, ds))
            f.seek(dr + 2)
            f.write(struct.pack("<I", cursor))
            f.seek(dr + 6)
            f.write(struct.pack(">I", cursor))
            _fixup_span(f, dr + 2, 8)
            occ.remove((da, da + span))
            cursor = max(cursor, occ[-1][1])  # gap placements can end past it
            occ.append((cursor, cursor + span))
            occ.sort()
            dirs[i] = (dp, cursor, ds, dr)
            lo, hi = da * SEC, (da + span) * SEC
            for _, _, _, r2 in ent:  # records inside the moved extent: the walk
                if lo <= r2 < hi:    # now reads the copy, not the original
                    off_remap[r2] = r2 - lo + cursor * SEC
            cursor += span
            maxend = max(maxend, cursor)
            gaps = gaps_of(occ)
            evicted.add(dr)
        for p, (lba, size, nxt, recoff) in order:
            recoff = off_remap.get(live.get(p, recoff), live.get(p, recoff))
            src = os.path.join(srcdir, p)
            if not os.path.exists(src):
                continue
            with open(src, "rb") as g:
                data = g.read()
            if data == read_file(f, lba, size):
                continue
            nsec = (len(data) + 2047) // 2048
            # last file (nxt None) is capped by cursor: growing it past the
            # original max end would overwrite files relocated there
            bound = nxt if nxt is not None else max(cursor, occ[-1][1])
            own = (lba, lba + (size + 2047) // 2048)
            if nsec > slot_room(lba, bound, own):
                if lba in movie_lbas:
                    raise ValueError(
                        f"{p}: MOVIE_ID.BIN pins LBA {lba}; cannot relocate"
                    )
                # a dir extent sitting in the slot is what blocks in-place growth
                for i, (dp, da, ds, dr) in enumerate(dirs):
                    if (
                        dr not in evicted
                        and dr != recoff  # the file's own extent is rewritten, not moved
                        and lba <= da
                        and da + (ds + 2047) // 2048 <= bound
                    ):
                        evict(i)
                if nsec > slot_room(lba, bound, own):
                    spot = next(
                        (g for g in gaps if g[1] - g[0] >= nsec), None
                    )
                    while spot is None:
                        moved = False
                        for i in sorted(
                            (i for i, d in enumerate(dirs) if d[3] not in evicted and d[3] != recoff),
                            key=lambda i: -dirs[i][2],
                        ):
                            da, ds = dirs[i][1], dirs[i][2]
                            span = (ds + 2047) // 2048
                            trial = [x for x in occ if x != (da, da + span)]
                            if not any(g[1] - g[0] >= nsec for g in gaps_of(trial)):
                                continue  # moving this extent frees nothing that fits
                            evict(i)
                            spot = next(
                                (g for g in gaps if g[1] - g[0] >= nsec), None
                            )
                            moved = True
                            break
                        if not moved:
                            if p in yama_paths:
                                raise ValueError(
                                    f"{p}: needs {nsec} contiguous sectors; no free run "
                                    f"fits and no dir extent yields one"
                                )
                            # tail last resort: directory-resolved members load
                            # fine there (v1.4.0 playtest); yamada-resolved ones
                            # never do (QA v21)
                            lba = max(cursor, occ[-1][1])
                            cursor = lba + nsec
                            break
                    if spot is not None:
                        lba = spot[0]
                occ.append((lba, lba + nsec))  # reserve the space taken: later
                occ.sort()                     # members must not pick it as free
                gaps = gaps_of(occ)
                f.seek(recoff + 2)
                f.write(struct.pack("<I", lba))
                f.seek(recoff + 6)
                f.write(struct.pack(">I", lba))
                _fixup_span(f, recoff + 2, 8)
            write_file(f, lba, data)
            if len(data) != size:
                f.seek(recoff + 10)
                f.write(struct.pack("<I", len(data)))
                f.seek(recoff + 14)
                f.write(struct.pack(">I", len(data)))
                _fixup_span(f, recoff + 10, 8)
            maxend = max(maxend, lba + nsec)
            changed += 1
    orig = os.path.getsize(binpath)
    with open(outpath, "r+b") as f:
        f.truncate(max(orig, maxend * SEC))
        if maxend * SEC > orig:  # image grew: keep the PVD volume size honest
            f.seek(16 * SEC + DATA_OFF + 80)
            f.write(struct.pack("<I", maxend))
            f.seek(16 * SEC + DATA_OFF + 84)
            f.write(struct.pack(">I", maxend))
            _fixup_span(f, 16 * SEC + DATA_OFF + 80, 8)
    yamada_sync(outpath, binpath)
    return changed


def edc(binpath: str) -> tuple[int, int]:
    """Recompute EDC/ECC of every Form1 sector in a MODE2/2352 bin, in place;
    -> (fixed, total). Form2/XA sectors are skipped (their bytes at 2072+ are
    live payload); stale Form1 codes still load on lenient emulators, so a
    full-disc pass is optional - only writes made outside this module need it."""
    fixed = total = 0
    with open(binpath, "r+b") as f:
        for s in range(os.path.getsize(binpath) // SEC):
            start = s * SEC
            f.seek(start)
            sec = bytearray(f.read(SEC))
            if len(sec) != SEC:
                break
            total += 1
            ref = bytearray(sec)
            fixup_sector(ref)
            if sec[2072:2352] != ref[2072:2352]:
                f.seek(start)
                f.write(ref)
                fixed += 1
    return fixed, total


def _content(blob: bytes) -> bytes:
    """`member_content` on bytes that are already in memory (see it for the
    detection order and why a failed decompression is not an error)."""
    if blob[8:10] == b"\x1f\x8b":
        try:
            return codecs.read_container(blob)[0]
        except (ValueError, zlib.error):  # read_container lets zlib.error through
            pass
    for off in (4, 8):
        if len(blob) <= off:
            continue
        declared = [struct.unpack_from("<I", blob, p)[0] for p in range(0, off, 4)]
        if len(blob) - off in declared:
            return bytes(codecs.lzss_decompress(blob[off:]))
    return blob


def member_content(path: str) -> bytes:
    """The content a disc member holds, whatever container wraps it.

    Detection order:
    1. a gzip container `u32 size + u32 scratch + gzip member` (the member's
       magic sits at offset 8);
    2. an LZSS stream whose body starts at offset 4 or 8, accepted only when
       one of the u32 fields in front of it declares the number of bytes after
       the header - LZSS "decompresses" any bytes at all, so without that
       check every raw file would look like a container;
    3. the raw bytes.

    A member that fails to decompress comes back as its raw bytes instead of
    raising: comparing bytes is all that can honestly be done with it, and raw
    bytes can never be mistaken for a re-encode of unchanged content.
    """
    with open(path, "rb") as f:
        return _content(f.read())


def _tree(dirpath: str) -> set[str]:
    """Relative `/`-separated paths of every file under `dirpath`."""
    out = set()
    for root, _dirs, names in os.walk(dirpath):
        for name in names:
            rel = os.path.relpath(os.path.join(root, name), dirpath)
            out.add(rel.replace(os.sep, "/"))
    return out


def diff_content(dir_a: str, dir_b: str) -> tuple[list[str], list[str]]:
    """Compare two unpacked disc trees by content rather than by bytes.

    A tool that rewrites every member it opens changes the bytes of members
    whose data it never touched; a byte diff cannot tell those apart from real
    edits, so an overlay built from it ships untested re-encodes into the disc.

    Returns:
        (changed, churn_only): sorted `/`-separated paths, relative to each
        tree, of files both trees hold whose bytes differ. `churn_only` means
        the decompressed content is identical, so it is safe to leave the
        original member alone; `changed` decompresses to different content (or
        is not a recognised container at all). Files present in only one tree
        are not reported - the layout table drives adds and removals.
    """
    changed: list[str] = []
    churn_only: list[str] = []
    for rel in sorted(_tree(dir_a) & _tree(dir_b)):
        parts = rel.split("/")
        with open(os.path.join(dir_a, *parts), "rb") as fa:
            a = fa.read()
        with open(os.path.join(dir_b, *parts), "rb") as fb:
            b = fb.read()
        if a == b:
            continue
        if _content(a) == _content(b):
            churn_only.append(rel)
        else:
            changed.append(rel)
    return changed, churn_only
