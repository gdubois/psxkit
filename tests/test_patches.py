"""Patch-format appliers, checked against patch bytes built here from each format's spec."""

import json
import struct
import zlib

import pytest

from psxkit import patches


def varint(value: int) -> bytes:
    """The BPS/UPS length encoding (high bit on the terminating byte)."""
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b)
            value -= 1
        else:
            out.append(b | 0x80)
            return bytes(out)


def trailer(source: bytes, target: bytes, body: bytes) -> bytes:
    return struct.pack("<III", zlib.crc32(source), zlib.crc32(target), zlib.crc32(body))


def bps(source: bytes, target: bytes, body: bytes) -> bytes:
    patch = b"BPS1" + varint(len(source)) + varint(len(target)) + varint(0) + body
    return patch + trailer(source, target, patch)


def test_bps_copies_then_literals():
    source = b"hello world"
    target = b"hello WORLD"
    body = (
        varint((6 - 1) << 3 | 0)  # SourceRead 6 bytes from the running source offset
        + varint((5 - 1) << 3 | 1)  # TargetRead 5 literal bytes
        + b"WORLD"
        + b"\xe8"
        + varint(0)  # end of patch, source seek 0
    )
    assert patches.bps_apply(bps(source, target, body), source) == target


def test_bps_target_copy_at_negative_delta():
    source = b"abcd"
    target = b"abcdabcd"  # then copy 4 B from target offset 0
    body = (
        varint((4 - 1) << 3 | 0)  # SourceRead 4
        + varint((4 - 1) << 3 | 3)  # TargetCopy 4
        + varint(9)  # signed delta (9 -> -4): back from the current target end to 0
        + b"\xe8"
        + varint(0)
    )
    assert patches.bps_apply(bps(source, target, body), source) == target


@pytest.mark.parametrize("flip", ["source", "target", "patch"])
def test_bps_rejects_bad_trailer(flip):
    source, target = b"abcd", b"abXd"
    body = (
        varint((2 - 1) << 3 | 0)  # SourceRead 2 -> "ab"
        + varint((2 - 1) << 3 | 1)  # TargetRead 2
        + b"Xd"
        + b"\xe8"
        + varint(0)
    )
    patch = bytearray(bps(source, target, body))
    index = {"source": 0, "target": 1, "patch": 2}[flip]
    off = len(patch) - 12 + index * 4
    patch[off] ^= 0xFF
    with pytest.raises(patches.PatchError, match="CRC mismatch"):
        patches.bps_apply(bytes(patch), source)


def test_bps_rejects_truncated_body():
    source, target = b"abcd", b"abcdefgh"
    body = (
        varint((8 - 1) << 3 | 1) + b"ab" + b"\xe8" + varint(0)
    )  # 8 declared, 2 present
    with pytest.raises(patches.PatchError, match="literal run"):
        patches.bps_apply(bps(source, target, body), source)


def test_ups_xor_and_growth_past_source():
    source = b"AAAA"
    target = b"ABCA\x00\x00"  # 4 xored bytes, then growth: UPS xors against zeros
    body = (
        b"\x00"  # xor 0 -> copy source[0]
        + b"\x03\x00"  # xor 3 -> 'A'^3 = 'B'
        + b"\x02\x00"  # xor 2 -> 'A'^2 = 'C'
        + b"\x00"  # xor 0 -> copy source[3]
        + b"\x00\x00"  # two zero xor values past the end of the source
    )
    patch = (
        b"UPS1" + varint(len(source)) + varint(len(target)) + varint(len(body)) + body
    )
    patch += trailer(source, target, patch)
    assert patches.ups_apply(patch, source) == target


def test_ips_record_rle_and_grow():
    source = b"hello world!"
    body = (
        b"\x00\x00\x06"
        + b"\x00\x05"
        + b"WORLD"  # offset 6, length 5
        + b"\x00\x00\x0b"
        + b"\x00\x00"
        + b"\x00\x03"
        + b"!"  # offset 11, RLE length 0, count 3 (grows the file by one)
        + b"\xff\xff\xff"
    )
    assert patches.ips_apply(b"PATCH" + body, source) == b"hello WORLD!!!"


def test_identify_and_rejects():
    assert patches.identify(b"BPS1...") == "bps"
    assert patches.identify(b"UPS1...") == "ups"
    assert patches.identify(b"PATCH..") == "ips"
    assert patches.identify(b"xDVS....") == "xdelta"
    with pytest.raises(patches.PatchError, match="unrecognized patch magic"):
        patches.identify(b"PPF03\x00..")
    with pytest.raises(patches.PatchError, match="xdelta3 binary"):
        patches.apply_bytes(b"xDVS....", b"data")


def test_apply_writes_file(tmp_path):
    source, target = b"abcd", b"abXd"
    body = (
        varint((2 - 1) << 3 | 0)
        + varint((2 - 1) << 3 | 1)
        + b"Xd"
        + b"\xe8"
        + varint(0)
    )
    base = tmp_path / "base.bin"
    base.write_bytes(source)
    (tmp_path / "p.bps").write_bytes(bps(source, target, body))
    out = patches.apply(str(tmp_path / "p.bps"), str(base))
    assert (tmp_path / "base.patched.bin").read_bytes() == target
    assert out == str(tmp_path / "base.patched.bin")


def test_manifest_roundtrip_and_tamper(tmp_path):
    for name in ("a.bin", "b.bin"):
        (tmp_path / name).write_bytes(name.encode() * 8)
    manifest = patches.write_manifest(
        [str(tmp_path / "a.bin"), str(tmp_path / "b.bin")], str(tmp_path / "m.json")
    )
    assert json.loads((tmp_path / "m.json").read_text()) == manifest
    assert patches.check_manifest(str(tmp_path), str(tmp_path / "m.json")) == []
    (tmp_path / "a.bin").write_bytes(b"different")
    (tmp_path / "b.bin").unlink()
    assert sorted(patches.check_manifest(str(tmp_path), str(tmp_path / "m.json"))) == [
        "a.bin",
        "b.bin",
    ]
