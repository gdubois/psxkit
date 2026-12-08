"""iso against a synthetic Mode 2 Form 1 image: listing, unpack, repack, EDC.

The image is 61 sectors: PVD at LBA 16, root directory at 18 (A.BIN, DIR/,
B.BIN), one subdirectory at 19 (DIR/C.BIN), file data at 20, 40 and 60, so
A.BIN has a 20-sector gap and DIR/C.BIN is the last file.
"""

import json
import os
import shutil
import struct
from pathlib import Path

import pytest

from psxkit import codecs, iso

SEC = iso.SEC

ROOT_LBA, DIR_LBA = 18, 19
A_LBA, A_SIZE = 20, 100
B_LBA, B_SIZE = 40, 50
C_LBA, C_SIZE = 60, 30
LAST_LBA = 60
NSECTORS = LAST_LBA + 1
FREE_LBA = LAST_LBA + 2  # pack's cursor: one sector past the last file


def _data(tag: int, n: int) -> bytes:
    return bytes((tag + i * 31) % 253 for i in range(n))


def _sector(payload: bytes) -> bytes:
    """MODE2/2352 sector with a zeroed header (Form1) and codes left for
    `iso.edc` to fill in."""
    return bytes(24) + payload.ljust(2048, b"\0") + bytes(SEC - 24 - 2048)


def _record(lba: int, size: int, name: bytes, is_dir: bool = False) -> bytes:
    ln = 33 + len(name)
    ln += ln % 2  # records are word-aligned
    rec = bytearray(ln)
    rec[0] = ln
    struct.pack_into("<I", rec, 2, lba)
    struct.pack_into(">I", rec, 6, lba)
    struct.pack_into("<I", rec, 10, size)
    struct.pack_into(">I", rec, 14, size)
    rec[25] = 0x02 if is_dir else 0x00
    rec[32] = len(name)
    rec[33 : 33 + len(name)] = name
    return bytes(rec)


def _pvd_payload() -> bytes:
    p = bytearray(2048)
    p[0] = 1
    p[1:6] = b"CD001"
    p[6] = 1
    struct.pack_into("<I", p, 80, NSECTORS)
    struct.pack_into(">I", p, 84, NSECTORS)
    struct.pack_into("<H", p, 128, 2048)
    struct.pack_into(">H", p, 130, 2048)
    p[156:190] = _record(ROOT_LBA, 2048, b"\x00", is_dir=True)
    return bytes(p)


def _image(path: str) -> str:
    root = (
        _record(A_LBA, A_SIZE, b"A.BIN;1")
        + _record(DIR_LBA, 2048, b"DIR", is_dir=True)  # dir records: no ";1"
        + _record(B_LBA, B_SIZE, b"B.BIN;1")
    )
    payloads = {
        16: _pvd_payload(),
        ROOT_LBA: root,
        DIR_LBA: _record(C_LBA, C_SIZE, b"C.BIN;1"),
        A_LBA: _data(1, A_SIZE),
        B_LBA: _data(2, B_SIZE),
        C_LBA: _data(3, C_SIZE),
    }
    with open(path, "wb") as f:
        f.writelines(_sector(payloads.get(lba, b"")) for lba in range(NSECTORS))
    # only the 6 payload sectors need codes; all-zero fillers keep their zeros
    assert iso.edc(path) == (6, NSECTORS)
    return path


@pytest.fixture
def disc(tmp_path):
    """(disc.bin path, unpacked tree ready to be edited and repacked)."""
    disc_bin = _image(str(tmp_path / "disc.bin"))
    out = tmp_path / "out"
    assert iso.unpack(disc_bin, str(out)) == 3
    return disc_bin, out


def test_unpack_paths_sizes_and_layout(tmp_path):
    disc_bin = _image(str(tmp_path / "disc.bin"))
    out = tmp_path / "out"
    assert iso.unpack(disc_bin, str(out)) == 3
    assert (out / "A.BIN").read_bytes() == _data(1, A_SIZE)
    assert (out / "B.BIN").read_bytes() == _data(2, B_SIZE)
    assert (out / "DIR" / "C.BIN").read_bytes() == _data(3, C_SIZE)
    slots = json.loads((out / "layout.json").read_text())
    assert slots["A.BIN"] == [A_LBA, A_SIZE, B_LBA, ROOT_LBA * SEC + iso.DATA_OFF]
    assert slots["B.BIN"][:3] == [B_LBA, B_SIZE, C_LBA]
    assert slots["DIR/C.BIN"][:3] == [C_LBA, C_SIZE, None]
    assert slots["DIR/C.BIN"][3] == DIR_LBA * SEC + iso.DATA_OFF
    assert iso.layout(disc_bin) == slots


def test_listing_requires_a_pvd(tmp_path):
    junk = tmp_path / "junk.bin"
    junk.write_bytes(bytes(20 * SEC))
    with pytest.raises(ValueError, match="no ISO9660 PVD at LBA16"):
        iso.listing(str(junk))


def test_read_file_raises_on_a_truncated_extent(tmp_path):
    disc_bin = _image(str(tmp_path / "disc.bin"))
    with open(disc_bin, "rb") as f:
        assert iso.read_file(f, C_LBA, C_SIZE) == _data(3, C_SIZE)
        with pytest.raises(EOFError):
            iso.read_file(f, C_LBA, 5000)


def test_pack_rewrites_a_same_size_change_in_place(disc, tmp_path):
    disc_bin, src = disc
    (src / "A.BIN").write_bytes(_data(9, A_SIZE))
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    files = sorted(e[:3] for e in iso.listing(packed) if not e[0].endswith("/"))
    assert files == [
        ("A.BIN", A_LBA, A_SIZE),
        ("B.BIN", B_LBA, B_SIZE),
        ("DIR/C.BIN", C_LBA, C_SIZE),
    ]
    with open(packed, "rb") as f:
        assert iso.read_file(f, A_LBA, A_SIZE) == _data(9, A_SIZE)
    assert iso.edc(packed) == (0, NSECTORS)  # every written sector has fresh codes


def test_pack_extends_a_longer_file_into_its_gap(disc, tmp_path):
    disc_bin, src = disc
    data = _data(9, 3000)  # 2 sectors, well inside the 20-sector gap
    (src / "A.BIN").write_bytes(data)
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    assert os.path.getsize(packed) == os.path.getsize(disc_bin)
    assert [e[:3] for e in iso.listing(packed) if e[0] == "A.BIN"] == [
        ("A.BIN", A_LBA, 3000)
    ]
    with open(packed, "rb") as f:
        assert iso.read_file(f, A_LBA, 3000) == data
        assert iso.read_file(f, B_LBA, B_SIZE) == _data(2, B_SIZE)  # gap neighbour
    assert iso.edc(packed) == (0, NSECTORS)


def test_pack_tail_places_a_directory_resolved_member(disc, tmp_path):
    disc_bin, src = disc
    data = _data(9, 25 * 2048)  # bigger than every run; no eviction yields one
    (src / "A.BIN").write_bytes(data)
    packed = str(tmp_path / "packed.bin")
    # directory-resolved members load fine from the tail (v1.4.0 playtest),
    # so an unplaceable growth grows the disc instead of failing the build
    assert iso.pack(disc_bin, str(src), packed) == 1
    assert [e[:3] for e in iso.listing(packed) if e[0] == "A.BIN"] == [
        ("A.BIN", FREE_LBA, len(data))
    ]
    with open(packed, "rb") as f:
        assert iso.read_file(f, FREE_LBA, len(data)) == data
    assert iso.edc(packed) == (0, os.path.getsize(packed) // SEC)


def test_pack_raises_for_a_yamada_member_that_cannot_be_placed(tmp_path):
    base = _yamada_image(str(tmp_path / "base.bin"))
    overlay = tmp_path / "ov"
    assert iso.unpack(base, str(overlay)) == 2
    (overlay / "F.BIN").write_bytes(_data(7, 25 * 2048))
    # the tail is not an option for a member INIT/YAMADA.BIN resolves (QA v21),
    # so an unplaceable growth must fail the build instead of shipping dead
    with pytest.raises(ValueError, match="needs 25 contiguous sectors"):
        iso.pack(base, str(overlay), str(tmp_path / "out.bin"))


def test_pack_relocates_a_file_into_a_free_run_between_members(disc, tmp_path):
    disc_bin, src = disc
    data = _data(9, 5 * 2048)  # past C's 2-sector tail slot; first fit is the A-B run
    (src / "DIR" / "C.BIN").write_bytes(data)
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    assert [e[:3] for e in iso.listing(packed) if e[0] == "DIR/C.BIN"] == [
        ("DIR/C.BIN", A_LBA + 1, len(data))
    ]
    assert os.path.getsize(packed) == os.path.getsize(disc_bin)
    with open(packed, "rb") as f:
        assert iso.read_file(f, A_LBA + 1, len(data)) == data
        assert iso.read_file(f, B_LBA, B_SIZE) == _data(2, B_SIZE)  # neighbour intact

def test_pack_refuses_to_relocate_a_pinned_file(disc, tmp_path):
    disc_bin, src = disc
    (src / "MINT").mkdir()
    (src / "MINT" / "MOVIE_ID.BIN").write_bytes(struct.pack("<I", B_LBA) + bytes(16))
    (src / "B.BIN").write_bytes(_data(9, 25 * 2048))
    packed = str(tmp_path / "packed.bin")
    with pytest.raises(ValueError, match="MOVIE_ID.BIN pins LBA 40; cannot relocate"):
        iso.pack(disc_bin, str(src), packed)
    packed2 = str(tmp_path / "packed2.bin")
    assert iso.pack(disc_bin, str(src), packed2, pin=False) == 1
    assert [e[:3] for e in iso.listing(packed2) if e[0] == "B.BIN"] == [
        ("B.BIN", FREE_LBA, 25 * 2048)
    ]


def test_write_file_stamps_a_header_on_headerless_space(tmp_path):
    path = str(tmp_path / "blank.bin")
    with open(path, "wb") as f:
        f.write(bytes(8 * SEC))
    with open(path, "r+b") as f:
        iso.write_file(f, 4, b"payload")
    with open(path, "rb") as f:
        f.seek(4 * SEC)
        sec = f.read(SEC)
    assert sec[0:2] == b"\x00\xff"
    m, rem = divmod(4 + 150, 4500)
    s, fr = divmod(rem, 75)
    bcd = lambda v: ((v // 10) << 4) | (v % 10)
    assert sec[12:16] == bytes([0, bcd(m), bcd(s), bcd(fr)])
    assert sec[24:24 + 7] == b"payload"


def _evict_image(path: str) -> str:
    """A disc whose file slot is occupied by a directory extent: A.BIN's
    slot [20,31) holds the 10-sector DIRX extent, so growing A.BIN needs
    the extent out of the way before anything else can use the run."""
    root = (
        _record(A_LBA, 2048, b"A.BIN;1")
        + _record(21, 10 * 2048, b"DIRX", is_dir=True)
        + _record(31, 3 * 2048, b"B.BIN;1")
    )
    a, b = _data(1, 2048), _data(2, 3 * 2048)
    payloads = {
        16: _pvd_payload(),
        18: root,
        20: a,
        21: _record(34, 2048, b"C.BIN;1"),
        31: b[0:2048],
        32: b[2048:4096],
        33: b[4096:],
        34: _data(3, 2048),
    }
    with open(path, "wb") as f:
        f.writelines(_sector(payloads.get(lba, b"")) for lba in range(45))
    return path


def test_pack_evicts_a_dir_extent_instead_of_writing_over_it(tmp_path):
    disc_bin = _evict_image(str(tmp_path / "disc.bin"))
    src = tmp_path / "out"
    assert iso.unpack(disc_bin, str(src)) == 3
    (src / "A.BIN").write_bytes(_data(9, 10 * 2048))
    with open(disc_bin, "rb") as f:
        extent = iso.read_file(f, 21, 10 * 2048)
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    files = sorted(e[:3] for e in iso.listing(packed) if not e[0].endswith("/"))
    assert files == [
        ("A.BIN", 20, 10 * 2048),
        ("B.BIN", 31, 3 * 2048),
        ("DIRX/C.BIN", 34, 2048),
    ]
    assert os.path.getsize(packed) == 46 * SEC
    with open(packed, "rb") as f:
        assert iso.read_file(f, 20, 10 * 2048) == _data(9, 10 * 2048)
        # the extent left verbatim at the tail; its records still list
        assert iso.read_file(f, 36, 10 * 2048) == extent


def test_pack_reserves_the_space_a_relocated_member_takes(tmp_path):
    # two relocations: the freed run fits the first but not the second, so
    # the second must take what is left, not the stale run (QA 2026-12-08:
    # two members shipped on one lba and the later write won)
    disc_bin = _evict_image(str(tmp_path / "disc.bin"))
    src = tmp_path / "out"
    assert iso.unpack(disc_bin, str(src)) == 3
    (src / "B.BIN").write_bytes(_data(9, 4 * 2048))
    (src / "DIRX" / "C.BIN").write_bytes(_data(3, 5 * 2048))
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 2
    files = sorted(e[:3] for e in iso.listing(packed) if not e[0].endswith("/"))
    assert files == [
        ("A.BIN", 20, 2048),
        ("B.BIN", 21, 4 * 2048),
        ("DIRX/C.BIN", 25, 5 * 2048),
    ]
    with open(packed, "rb") as f:
        assert iso.read_file(f, 21, 4 * 2048) == _data(9, 4 * 2048)
        assert iso.read_file(f, 25, 5 * 2048) == _data(3, 5 * 2048)
    assert os.path.getsize(packed) == 46 * SEC


def _packed_image(path: str) -> str:
    """A disc with no free run at all: A.BIN [20,21), the 14-sector DIRX
    extent [21,35), B.BIN [35,47), C.BIN [47,48)."""
    root = (
        _record(A_LBA, 2048, b"A.BIN;1")
        + _record(21, 14 * 2048, b"DIRX", is_dir=True)
        + _record(35, 12 * 2048, b"B.BIN;1")
    )
    b = _data(2, 12 * 2048)
    payloads = {
        16: _pvd_payload(),
        18: root,
        20: _data(1, 2048),
        21: _record(47, 2048, b"C.BIN;1"),
        47: _data(3, 2048),
    }
    payloads.update({35 + i: b[i * 2048 : (i + 1) * 2048] for i in range(12)})
    with open(path, "wb") as f:
        f.writelines(_sector(payloads.get(lba, b"")) for lba in range(48))
    return path


def test_pack_keeps_same_size_rewrites_off_the_free_runs(tmp_path):
    # On a disc with no free run, a same-size rewrite must stay in its slot;
    # only the growth may evict the dir extent, and it must still find the
    # whole run (QA 2026-12-08: the rewrite entered the relocate path, ate 7
    # of the run the 64-sector yamada member then needed, build raised).
    disc_bin = _packed_image(str(tmp_path / "disc.bin"))
    src = tmp_path / "out"
    assert iso.unpack(disc_bin, str(src)) == 3
    (src / "A.BIN").write_bytes(_data(9, 2048))
    (src / "B.BIN").write_bytes(_data(9, 14 * 2048))
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 2
    files = sorted(e[:3] for e in iso.listing(packed) if not e[0].endswith("/"))
    assert files == [
        ("A.BIN", 20, 2048),
        ("B.BIN", 21, 14 * 2048),
        ("DIRX/C.BIN", 47, 2048),
    ]
    assert os.path.getsize(packed) == 63 * SEC

def test_pack_patches_the_walk_record_not_a_stale_duplicate(tmp_path):
    # SAC images keep stale duplicate dir sectors off the PVD-rooted walk; the
    # layout may record one of those. pack must patch the record listing walks.
    disc_bin = _evict_image(str(tmp_path / "disc.bin"))
    src = tmp_path / "out"
    assert iso.unpack(disc_bin, str(src)) == 3
    (src / "A.BIN").write_bytes(_data(9, 10 * 2048))
    with open(disc_bin, "rb") as f:
        root_dir = iso.read_file(f, ROOT_LBA, 2048)
    with open(disc_bin, "r+b") as f:
        f.seek(0, 2)
        decoy = (f.tell() // SEC + 3) * SEC + 24
        f.write(_sector(b"") * 4)
        f.seek(decoy)
        f.write(root_dir)
    with open(src / "layout.json", "w") as jf:
        json.dump({"A.BIN": [A_LBA, 2048, None, decoy]}, jf)
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    entries = {e[0]: e for e in iso.listing(packed)}
    assert entries["A.BIN"][2] == 10 * 2048
    with open(packed, "rb") as f:
        walked = iso.read_file(f, ROOT_LBA, 2048)
        stale = iso.read_file(f, decoy // SEC, 2048)
    assert struct.unpack("<I", walked[2:6])[0] == entries["A.BIN"][1]
    assert struct.unpack("<I", stale[2:6])[0] == A_LBA
    # the size patch landed on the walked record; the duplicate kept the old one
    assert struct.unpack("<I", walked[10:14])[0] == 10 * 2048
    assert struct.unpack("<I", stale[10:14])[0] == 2048

def test_edc_repairs_damaged_sector_codes(tmp_path):
    disc_bin = _image(str(tmp_path / "disc.bin"))
    assert iso.edc(disc_bin) == (0, NSECTORS)
    with open(disc_bin, "r+b") as f:
        f.seek(A_LBA * SEC + 2072)
        f.write(bytes(4))  # zero this Form1 sector's EDC
    assert iso.edc(disc_bin) == (1, NSECTORS)
    assert iso.edc(disc_bin) == (0, NSECTORS)


def _put(root: Path, rel: str, data: bytes) -> None:
    """One file inside a synthetic unpacked tree."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _lzss_literals(payload: bytes) -> bytes:
    """`payload` as an LZSS stream built only from literal tokens: decodes to
    `payload`, and for compressible data is not what `lzss_compress` emits."""
    out = bytearray()
    for i in range(0, len(payload), 8):
        chunk = payload[i : i + 8]
        out.append((1 << len(chunk)) - 1)  # one flag bit per literal
        out.extend(chunk)
    return bytes(out)


def test_diff_content_ignores_byte_identical_files(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):
        _put(root, "A.BIN", _data(1, 200))
    assert iso.diff_content(str(a), str(b)) == ([], [])


def test_diff_content_reports_a_plain_change(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _put(a, "A.BIN", b"FIELD TEXT OLD")
    _put(b, "A.BIN", b"FIELD TEXT NEW")
    assert iso.diff_content(str(a), str(b)) == (["A.BIN"], [])


def test_diff_content_reports_gzip_re_encode_as_churn(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    payload = _data(3, 500)
    _put(a, "BATTLE/BATINI.X", codecs.write_container(payload, 0, level=9))
    _put(b, "BATTLE/BATINI.X", codecs.write_container(payload, 0, level=6))
    assert iso.diff_content(str(a), str(b)) == ([], ["BATTLE/BATINI.X"])


def test_diff_content_reports_lzss_re_encode_as_churn(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    payload = b"SHINRA" * 60
    packed = bytes(codecs.lzss_compress(payload))
    literals = _lzss_literals(payload)
    assert packed != literals  # an identical fixture would prove nothing
    _put(a, "WORLD/WMAP.BIN", struct.pack("<I", len(packed)) + packed)
    _put(b, "WORLD/WMAP.BIN", struct.pack("<I", len(literals)) + literals)
    # the other header shape: u32 decompressed size + u32 stream size + stream
    _put(a, "MENU/MENU.BIN", struct.pack("<II", len(payload), len(packed)) + packed)
    _put(b, "MENU/MENU.BIN", struct.pack("<II", len(payload), len(literals)) + literals)
    assert iso.diff_content(str(a), str(b)) == (
        [],
        ["MENU/MENU.BIN", "WORLD/WMAP.BIN"],
    )


def test_diff_content_reports_nested_paths_with_slashes(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _put(a, "INIT/KERNEL.BIN", codecs.write_container(_data(5, 300), 0, level=6))
    _put(b, "INIT/KERNEL.BIN", codecs.write_container(_data(6, 300), 0, level=6))
    assert iso.diff_content(str(a), str(b)) == (["INIT/KERNEL.BIN"], [])


def test_diff_content_never_calls_a_dead_container_churn(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    head = struct.pack("<II", 4096, 0)  # container header over a dead member
    _put(a, "BAD.BIN", head + b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x00nope")
    _put(b, "BAD.BIN", head + b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x00other")
    assert iso.diff_content(str(a), str(b)) == (["BAD.BIN"], [])


def test_diff_content_ignores_files_only_one_tree_holds(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _put(a, "ONLY_A.BIN", b"a")
    _put(b, "ONLY_B.BIN", b"b")
    assert iso.diff_content(str(a), str(b)) == ([], [])


def _yamada_image(path: str) -> str:
    """Minimal image with INIT/YAMADA.BIN: pairs for itself and F.BIN."""
    root = _record(19, 2048, b"INIT", is_dir=True) + _record(40, 30, b"F.BIN;1")
    payloads = {
        16: _pvd_payload(),
        18: root,
        19: _record(20, 16, b"YAMADA.BIN;1"),
        20: struct.pack("<6I", 20, 16, 40, 30, 0, 0),
        40: _data(2, 30),
    }
    with open(path, "wb") as f:
        f.writelines(_sector(payloads.get(lba, b"")) for lba in range(44))
    assert iso.edc(path) == (5, 44)
    return path


def test_yamada_sync_repoints_a_relocated_member(tmp_path):
    base = _yamada_image(str(tmp_path / "base.bin"))
    out = str(tmp_path / "out.bin")
    shutil.copyfile(base, out)
    with open(out, "r+b") as f:
        recoff = iso.layout(out)["F.BIN"][3]
        f.seek(recoff + 2)
        f.write(struct.pack("<I", 42))
        f.seek(recoff + 6)
        f.write(struct.pack(">I", 42))
        iso._fixup_span(f, recoff + 2, 8)
        iso.write_file(f, 42, _data(2, 30))
    assert iso.yamada_sync(out, base) == 1
    with open(out, "rb") as f:
        pairs = struct.unpack("<4I", bytes(iso.read_file(f, 20, 16)))
    assert pairs == (20, 16, 42, 30)


def test_pack_syncs_yamada_after_a_resize(tmp_path):
    base = _yamada_image(str(tmp_path / "base.bin"))
    overlay = tmp_path / "ov"
    assert iso.unpack(base, str(overlay)) == 2
    (overlay / "F.BIN").write_bytes(_data(7, 90))
    out = str(tmp_path / "out.bin")
    assert iso.pack(base, str(overlay), out) == 1
    with open(out, "rb") as f:
        pairs = struct.unpack("<4I", bytes(iso.read_file(f, 20, 16)))
    assert pairs == (20, 16, 40, 90)
