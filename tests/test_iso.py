"""iso against a synthetic Mode 2 Form 1 image: listing, unpack, repack, EDC.

The image is 61 sectors: PVD at LBA 16, root directory at 18 (A.BIN, DIR/,
B.BIN), one subdirectory at 19 (DIR/C.BIN), file data at 20, 40 and 60, so
A.BIN has a 20-sector gap and DIR/C.BIN is the last file.
"""

import json
import os
import struct

import pytest

from psxkit import iso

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


def test_pack_relocates_a_file_with_no_gap_room(disc, tmp_path):
    disc_bin, src = disc
    data = _data(9, 25 * 2048)  # bigger than the gap: goes past the last file
    (src / "A.BIN").write_bytes(data)
    packed = str(tmp_path / "packed.bin")
    assert iso.pack(disc_bin, str(src), packed) == 1
    end = FREE_LBA + 25
    assert [e[:3] for e in iso.listing(packed) if e[0] == "A.BIN"] == [
        ("A.BIN", FREE_LBA, len(data))
    ]
    assert os.path.getsize(packed) == end * SEC
    with open(packed, "rb") as f:
        assert iso.read_file(f, FREE_LBA, len(data)) == data
        # the PVD volume size follows the grown image
        assert struct.unpack_from("<I", iso.sector(f, 16), 80)[0] == end
        assert struct.unpack_from(">I", iso.sector(f, 16), 84)[0] == end


def test_pack_refuses_to_relocate_a_pinned_file(disc, tmp_path):
    disc_bin, src = disc
    (src / "MINT").mkdir()
    (src / "MINT" / "MOVIE_ID.BIN").write_bytes(struct.pack("<I", B_LBA) + bytes(16))
    (src / "B.BIN").write_bytes(_data(9, 25 * 2048))
    packed = str(tmp_path / "packed.bin")
    with pytest.raises(ValueError, match="MOVIE_ID.BIN pins LBA 40; cannot relocate"):
        iso.pack(disc_bin, str(src), packed)
    assert iso.pack(disc_bin, str(src), packed, pin=False) == 1
    assert [e[1] for e in iso.listing(packed) if e[0] == "B.BIN"] == [FREE_LBA]


def test_edc_repairs_damaged_sector_codes(tmp_path):
    disc_bin = _image(str(tmp_path / "disc.bin"))
    assert iso.edc(disc_bin) == (0, NSECTORS)
    with open(disc_bin, "r+b") as f:
        f.seek(A_LBA * SEC + 2072)
        f.write(bytes(4))  # zero this Form1 sector's EDC
    assert iso.edc(disc_bin) == (1, NSECTORS)
    assert iso.edc(disc_bin) == (0, NSECTORS)
