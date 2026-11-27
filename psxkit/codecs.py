"""On-disc data containers: the PS1 LZSS member and the sized gzip container.

`gzip_member` writes the on-disc gzip form: mtime 0, no name/fextra, and the two header
flavours discs carry - XFL=00/OS=00 (FF7's own members, `BATTLE/BATINI.X`, `BATTLE/BATTLE.X`
on retail) and XFL=02/OS=03 (members written by mod tooling). The header is exact; the
deflate *stream* matches an existing member only if that member was itself deflated by zlib
at the same level - FF7's shipped members come from another engine, so rewriting one yields
valid but not byte-identical bytes. `read_container`/`write_container` therefore round-trip
contents, not the original bytes. The container form is
`u32 inflated size + u32 scratch + gzip member`; `scratch` is whatever the game's own loader
field held (often 0) and is carried through unchanged.
`lzss_*` is the 4096-byte-window LZSS those discs use: references of 3..18
bytes, 8 tokens per flags byte.

LZSS ported from Christian Bauer's ff7.lzss, whose permission notice follows:
Copyright (C) Christian Bauer <www.cebix.net>
Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.
"""

import gzip
import struct
import zlib

WSIZE = 0x1000  # window size
WMASK = 0x0FFF  # window offset bit mask

MAX_REF_LEN = 18  # maximum reference length
MIN_REF_LEN = 3  # minimum reference length


def lzss_decompress(data: bytes | bytearray) -> bytearray:
    """Decompress an LZSS stream into a bytearray (a truncated trailing token
    is ignored, matching the on-disc decompressor)."""
    i = 0  # input offset
    data_size = len(data)
    j = 0  # output offset
    output = bytearray()

    while i < data_size:
        flags = data[i]  # next flags byte
        i += 1

        for bit in range(8):  # 8 literals or references
            if i >= data_size:
                break

            if flags & (1 << bit):
                output.append(data[i])  # literal
                i += 1
                j += 1

            else:
                # Strange encoding: lower 8 bits of the offset in the first
                # byte, upper 4 bits of the offset in the upper 4 of the next.
                if i + 1 >= data_size:
                    break  # truncated stream: trailing token incomplete
                offset = data[i] | ((data[i + 1] & 0xF0) << 4)
                length = (data[i + 1] & 0x0F) + MIN_REF_LEN
                i += 2

                ref = j - ((j + 0xFEE - offset) & 0xFFF)
                while length > 0:
                    if ref < 0 or ref >= j:  # before start / self at head: 0 bytes
                        output.append(0)
                    else:
                        output.append(output[ref])
                    j += 1
                    ref += 1
                    length -= 1

    return output


class _Dictionary:
    """Sliding 4096-byte dictionary for LZSS compression. For each reference
    length there is a mapping from substrings to dictionary offsets, plus a
    reverse mapping so obsolete entries can be dropped cheaply."""

    def __init__(self) -> None:
        self.d: list[dict[bytes, int]] = [{} for _ in range(MAX_REF_LEN + 1)]
        self.ptr = 0
        self.r: list[dict[int, bytes]] = [{} for _ in range(MAX_REF_LEN + 1)]

    def add(self, s: bytes | bytearray) -> None:
        """Add all initial substrings of `s` (up to MAX_REF_LEN) to the
        dictionary, replacing whatever occupied that slot before."""
        s = bytes(s)

        max_length = min(MAX_REF_LEN, len(s))
        offset = self.ptr

        for length in range(MIN_REF_LEN, max_length + 1):
            substr = s[:length]
            try:
                prev_offset = self.d[length][substr]
                del self.r[length][prev_offset]
            except KeyError:
                pass
            try:
                prev_substr = self.r[length][offset]
                del self.d[length][prev_substr]
            except KeyError:
                pass

            self.d[length][substr] = offset
            self.r[length][offset] = substr

        self.ptr = (self.ptr + 1) & WMASK

    def find(self, s: bytes | bytearray) -> tuple[int, int]:
        """Longest initial substring of `s` present in the dictionary as an
        (offset, length) pair.

        Raises:
            KeyError: if no reference of at least MIN_REF_LEN bytes is found.
        """
        s = bytes(s)

        max_length = min(MAX_REF_LEN, len(s))

        for length in range(max_length, MIN_REF_LEN - 1, -1):
            substr = s[:length]
            try:
                offset = self.d[length][substr]
                # the on-disc decompressor can't handle a self-reference
                if offset != self.ptr:
                    return (offset, length)
            except KeyError:
                pass

        raise KeyError


def lzss_compress(data: bytes | bytearray) -> bytearray:
    """Compress to an LZSS stream (bytearray), longest-match-first within the
    4096-byte window; -> the compressed bytes."""
    dictionary = _Dictionary()

    # Prime the dictionary with the zeros the window starts out holding.
    dictionary.ptr = WSIZE - 2 * MAX_REF_LEN
    for i in range(MAX_REF_LEN):
        dictionary.add(b"\0" * (MAX_REF_LEN - i) + data[:i])

    output = bytearray()
    i = 0
    data_size = len(data)

    while i < data_size:
        accum = bytearray()
        flags = 0
        for bit in range(8):  # 8 literals or references per flags byte
            if i >= data_size:
                break

            try:
                offset, length = dictionary.find(data[i : i + MAX_REF_LEN])
                accum.append(offset & 0xFF)
                accum.append(((offset >> 4) & 0xF0) | (length - MIN_REF_LEN))
                for j in range(length):
                    dictionary.add(data[i + j : i + j + MAX_REF_LEN])
                i += length

            except KeyError:
                accum.append(data[i])  # literal
                flags |= 1 << bit
                dictionary.add(data[i : i + MAX_REF_LEN])
                i += 1

        output.append(flags)
        output.extend(accum)

    return output


def gzip_member(data: bytes, level: int) -> bytes:
    """`data` as a gzip member in the on-disc form: mtime 0, no name/fextra,
    level 6 -> XFL=00/OS=00, level 9 -> XFL=02/OS=03.

    Raises:
        ValueError: for any other level (no other on-disc header is known, and
        inventing one would silently write a member the game never shipped).
    """
    if level not in (6, 9):
        raise ValueError(f"level must be 6 or 9, got {level}")
    xfl, os_bytes = (0x00, 0x00) if level == 6 else (0x02, 0x03)
    co = zlib.compressobj(level, zlib.DEFLATED, -15)
    raw = co.compress(data) + co.flush()
    return (
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00"
        + bytes((xfl, os_bytes))
        + raw
        + struct.pack("<II", zlib.crc32(data), len(data))
    )


def gunzip_member(member: bytes) -> bytes:
    """The stored bytes of an on-disc gzip member (its CRC/size trailer is checked
    by `gzip`, so a bad header raises OSError and a damaged stream `zlib.error`)."""
    return gzip.decompress(member)


def read_container(blob: bytes) -> tuple[bytes, int]:
    """(decompressed, scratch) out of `u32 size + u32 scratch + gzip member`.

    Raises:
        ValueError: if the body is not a gzip member, or the member inflates
            to a different size than the container declares.
    """
    size, scratch = struct.unpack_from("<II", blob)
    try:
        data = gunzip_member(blob[8:])
    except (OSError, zlib.error) as e:  # BadGzipFile subclasses OSError; a
        # damaged deflate stream raises zlib.error
        raise ValueError(f"not a gzip container: {e}") from e
    if size != len(data):
        raise ValueError(f"container declares {size}, member inflates to {len(data)}")
    return data, scratch


def write_container(decompressed: bytes, scratch: int, level: int = 6) -> bytes:
    """The container around `decompressed`, keeping `scratch`; `level` picks
    the on-disc member form (6 for the XFL=00 modules, 9 for the XFL=02 ones).

    Raises:
        ValueError: for any gzip level other than 6 or 9.
    """
    return struct.pack("<II", len(decompressed), scratch) + gzip_member(
        decompressed, level
    )
