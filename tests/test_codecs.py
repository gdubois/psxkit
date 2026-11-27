"""codecs against hand-built containers and synthetic LZSS buffers."""

import struct
import zlib

import pytest

from psxkit import codecs

DATA = b"SHINRA\x00" * 200 + bytes(range(256)) + b"\xff\x00" * 64


def test_gzip_member_level6_header():
    member = codecs.gzip_member(DATA, 6)
    assert member[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x00"  # XFL/OS 00
    assert member[-8:] == struct.pack("<II", zlib.crc32(DATA), len(DATA))
    assert codecs.gunzip_member(member) == DATA


def test_gzip_member_level9_header():
    member = codecs.gzip_member(DATA, 9)
    assert member[:8] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00"  # mtime 0
    assert (member[8], member[9]) == (0x02, 0x03)  # XFL=02, OS=Unix
    assert member[-8:] == struct.pack("<II", zlib.crc32(DATA), len(DATA))
    assert codecs.gunzip_member(member) == DATA


def test_gzip_member_rejects_other_levels():
    with pytest.raises(ValueError, match=r"level must be 6 or 9, got 1"):
        codecs.gzip_member(DATA, 1)


def test_container_round_trip_keeps_scratch():
    for level in (6, 9):
        blob = codecs.write_container(DATA, 0x5A5A, level)
        assert blob[:8] == struct.pack("<II", len(DATA), 0x5A5A)
        assert blob[8:] == codecs.gzip_member(DATA, level)
        assert codecs.read_container(blob) == (DATA, 0x5A5A)


def test_container_rejects_broken_bodies():
    with pytest.raises(ValueError, match="not a gzip container"):
        codecs.read_container(struct.pack("<II", 8, 0) + b"nope nope")
    blob = bytearray(codecs.write_container(DATA, 0))
    blob[0] = 0x01  # declared size no longer matches the member
    with pytest.raises(ValueError, match=r"container declares 1537, member inflates"):
        codecs.read_container(bytes(blob))
    blob = bytearray(codecs.write_container(DATA, 0, level=9))
    blob[20] ^= 0xFF  # a valid header over a damaged deflate stream
    with pytest.raises(ValueError, match="not a gzip container"):
        codecs.read_container(bytes(blob))


def test_lzss_round_trips_and_is_stable():
    packed = bytes(codecs.lzss_compress(DATA))
    assert bytes(codecs.lzss_decompress(packed)) == DATA
    assert len(packed) < len(DATA)  # the repeats became dictionary references
    again = bytes(codecs.lzss_compress(codecs.lzss_decompress(packed)))
    assert again == packed  # recompressing the decoded bytes is byte-stable


def test_lzss_literals_empty_and_incompressible():
    # flags 0xFF = eight literals follow, so one byte per token
    assert codecs.lzss_decompress(bytes([0xFF]) + b"abc") == bytearray(b"abc")
    assert bytes(codecs.lzss_compress(b"")) == b""
    assert bytes(codecs.lzss_decompress(b"")) == b""
    single = bytes(range(256))
    assert bytes(codecs.lzss_decompress(codecs.lzss_compress(single))) == single
