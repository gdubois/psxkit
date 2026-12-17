"""Code-cave search, validation and claim registry for PS1 module images.

A code cave is a run of unused bytes inside a loaded module image (the boot
EXE or an overlay module) that a patch repurposes for new instructions. This
module shares three pieces:

- :func:`find_zero_runs` locates candidate caves: maximal runs of zero bytes.
- :func:`census` scans an image for references into a range - pointer words,
  ``lui``+offset address materializations and ``j``/``jal`` targets - so a
  cave can be validated against readers and writers before code lands there.
- :class:`CaveMap` is the registry of claimed spans: every patch that writes
  into a cave registers its span through it, and overlapping claims raise at
  build time instead of corrupting each other's code at runtime.
- :func:`load_registry` / :func:`save_registry` persist the maps to a cave map
  file, one entry per module image, so the record of where each claimed
  function lives outlives a single build and the next patch can check it.

Images are ``bytes``; pass ``endian`` to match the image being scanned.
This repo's module/EXE file images - and PCSX-Redux guest RAM dumps, which
re-serialize every word little-endian - are little-endian per word, so the
big-endian default silently misses their references (2026-12-17: two live
``jal`` targets decoded to noise under ``big``, waving an invalid cave
through). The default suits untouched big-endian PS1 images elsewhere.

Scope limits, both covered empirically by a watch probe rather than this
census: a reference built through a pointer held in a register (the census
sees adjacent ``lui`` materializations only), and a neighbouring table that
overruns into the cave at runtime (no instruction names the cave address;
the credits scene died exactly this way on an earlier site).
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path

_ENDIAN_FORMATS = {"big": ">I", "little": "<I"}

_OP_J = 0x02
_OP_JAL = 0x03
_OP_LUI = 0x0F
_OP_ADDIU = 0x09
_OP_ORI = 0x0D
# Signed-offset memory ops: 0x20-0x25 (lb..lhu) and 0x28-0x2B (sb..swl).
_MEM_OPS = frozenset(range(0x20, 0x26)) | frozenset(range(0x28, 0x2C))


class CaveError(Exception):
    """Raised for invalid cave spans, overlapping claims or failed validation."""


@dataclass(frozen=True)
class Reference:
    """One reference into a scanned range, with context for adjudication."""

    kind: str
    addr: int
    target: int
    detail: str
    context: tuple[int, ...]


@dataclass(frozen=True)
class CaveClaim:
    """A registered cave span: the bytes one patch owns inside a module."""

    name: str
    start: int
    size: int

    @property
    def end(self) -> int:
        """The first address past the span."""
        return self.start + self.size


@dataclass(frozen=True)
class CaveReport:
    """Validation outcome for one cave span."""

    start: int
    size: int
    all_zero: bool
    references: tuple[Reference, ...]

    @property
    def ok(self) -> bool:
        """True when the span is untouched padding with no references."""
        return self.all_zero and not self.references


def _signed_imm(value: int) -> int:
    """Reinterpret a 16-bit immediate as a signed offset."""
    return value - 0x10000 if value & 0x8000 else value


def _context(image: bytes, off: int, fmt: str) -> tuple[int, ...]:
    """The six word-aligned neighbours of ``off``, for adjudication."""
    out = []
    for delta in (-12, -8, -4, 4, 8, 12):
        pos = off + delta
        if 0 <= pos <= len(image) - 4:
            out.append(struct.unpack_from(fmt, image, pos)[0])
    return tuple(out)


def find_zero_runs(
    image: bytes, min_len: int, *, base: int = 0
) -> list[tuple[int, int]]:
    """Maximal runs of at least ``min_len`` zero bytes in ``image``.

    Args:
        image: bytes to scan.
        min_len: shortest run worth reporting.
        base: guest address of ``image[0]``; runs are reported as addresses.

    Returns:
        ``(address, length)`` pairs in file order.
    """
    return [
        (base + match.start(), len(match.group()))
        for match in re.finditer(rb"\x00+", image)
        if len(match.group()) >= min_len
    ]


def _lui_hit(
    image: bytes, off: int, fmt: str, page: int, lo: int, hi: int, base: int
) -> Reference | None:
    """The first in-range offset op within three instructions of a ``lui``."""
    for step in range(1, 4):
        pos = off + 4 * step
        if pos + 4 > len(image):
            return None
        word = struct.unpack_from(fmt, image, pos)[0]
        op = word >> 26
        if op == _OP_ADDIU:
            target = page + _signed_imm(word & 0xFFFF)
        elif op == _OP_ORI:
            target = page + (word & 0xFFFF)
        elif op in _MEM_OPS:
            target = page + _signed_imm(word & 0xFFFF)
        else:
            continue
        if lo <= target < hi:
            return Reference(
                "lui_offset",
                base + off,
                target,
                f"lui {page:#010x} + op {op:#04x} -> {target:#010x}",
                _context(image, off, fmt),
            )
    return None


def census(
    image: bytes, lo: int, hi: int, *, base: int = 0, endian: str = "big"
) -> list[Reference]:
    """Every reference into ``[lo, hi)`` found among word-aligned image words.

    Kinds: ``pointer`` (a word whose value lands in the range), ``lui_offset``
    (a ``lui`` forming the page of a hit, with the offset op within three
    instructions) and ``jump`` (a ``j``/``jal`` whose absolute target lands in
    the range). Each hit carries its six surrounding words so a data
    coincidence can be told from a live reference.

    Args:
        image: bytes to scan.
        lo: first address of the range.
        hi: one past the last address of the range.
        base: guest address of ``image[0]``.
        endian: word order of the image; ``little`` for this repo's file
            images and PCSX-Redux RAM dumps, ``big`` (the default) for
            untouched big-endian PS1 images.

    Returns:
        Hits in image order.
    """
    fmt = _ENDIAN_FORMATS[endian]
    hits: list[Reference] = []
    for off in range(0, len(image) - 3, 4):
        word = struct.unpack_from(fmt, image, off)[0]
        addr = base + off
        if lo <= word < hi:
            hits.append(
                Reference(
                    "pointer",
                    addr,
                    word,
                    f"data word {word:#010x}",
                    _context(image, off, fmt),
                )
            )
        op = word >> 26
        if op == _OP_LUI:
            hit = _lui_hit(image, off, fmt, (word & 0xFFFF) << 16, lo, hi, base)
            if hit is not None:
                hits.append(hit)
        elif op in (_OP_J, _OP_JAL):
            target = ((addr + 4) & 0xF0000000) | ((word & 0x03FFFFFF) << 2)
            if lo <= target < hi:
                hits.append(
                    Reference(
                        "jump",
                        addr,
                        target,
                        f"{'jal' if op == _OP_JAL else 'j'} {target:#010x}",
                        _context(image, off, fmt),
                    )
                )
    return hits


def validate(
    image: bytes, start: int, size: int, *, base: int = 0, endian: str = "big"
) -> CaveReport:
    """Validate a cave span: untouched padding plus a reference census.

    Args:
        image: bytes of the module image.
        start: first address of the span.
        size: span length in bytes.
        base: guest address of ``image[0]``.
        endian: word order of the image; see :func:`census`.

    Returns:
        The span's :class:`CaveReport`.

    Raises:
        CaveError: the span leaves the image.
    """
    off = start - base
    if off < 0 or off + size > len(image):
        raise CaveError(f"span {start:#010x}+{size} leaves the image")
    return CaveReport(
        start,
        size,
        not any(image[off : off + size]),
        tuple(census(image, start, start + size, base=base, endian=endian)),
    )


class CaveMap:
    """Registry of cave claims over one module image span."""

    def __init__(self, lo: int, hi: int) -> None:
        """Start a map for the guest-address span ``[lo, hi)``.

        Args:
            lo: first address the module occupies.
            hi: one past the last address the module occupies.
        """
        self._lo = lo
        self._hi = hi
        self._claims: list[CaveClaim] = []

    @property
    def claims(self) -> tuple[CaveClaim, ...]:
        """Registered claims in allocation order."""
        return tuple(self._claims)

    @property
    def span(self) -> tuple[int, int]:
        """The image span ``[lo, hi)`` the map covers."""
        return self._lo, self._hi

    def allocate(self, name: str, start: int, size: int) -> None:
        """Claim ``[start, start + size)`` for patch ``name``.

        Re-claiming the same name moves the recorded span (the map file must
        record where each claimed function lives now); claiming over a span
        owned by another name raises.

        Args:
            name: patch name owning the span.
            start: first address of the span.
            size: span length in bytes.

        Raises:
            CaveError: empty span, span outside ``[lo, hi)``, or overlap with
                a differently named claim.
        """
        if size <= 0:
            raise CaveError(f"claim {name!r} has an empty span at {start:#010x}")
        if start < self._lo or start + size > self._hi:
            raise CaveError(f"claim {name!r} {start:#010x}+{size} leaves the image")
        for claim in self._claims:
            if claim.name != name and start < claim.end and claim.start < start + size:
                raise CaveError(
                    f"claim {name!r} {start:#010x}+{size} overlaps {claim.name!r} "
                    f"{claim.start:#010x}+{claim.size}"
                )
        for index, claim in enumerate(self._claims):
            if claim.name == name:
                self._claims[index] = CaveClaim(name, start, size)
                return
        self._claims.append(CaveClaim(name, start, size))


def load_registry(path: str | Path) -> dict[str, CaveMap]:
    """Read a cave map file written by :func:`save_registry`.

    Args:
        path: file location; a missing file means no claims recorded yet.

    Returns:
        Module key to its :class:`CaveMap`. Addresses are hex strings in the
        file, sizes plain integers.
    """
    file = Path(path)
    if not file.exists():
        return {}
    with file.open(encoding="utf-8") as handle:
        raw = json.load(handle)
    registry: dict[str, CaveMap] = {}
    for key, module in raw.items():
        lo, hi = (int(value, 0) for value in module["span"])
        cmap = CaveMap(lo, hi)
        for claim in module["claims"]:
            cmap.allocate(claim["name"], int(claim["start"], 0), claim["size"])
        registry[key] = cmap
    return registry


def save_registry(path: str | Path, registry: dict[str, CaveMap]) -> None:
    """Write ``registry`` to ``path`` as JSON, one entry per module image.

    Args:
        path: file location; parent directories must exist.
        registry: module key to its :class:`CaveMap`.
    """
    payload = {
        key: {
            "span": [f"{cmap.span[0]:#x}", f"{cmap.span[1]:#x}"],
            "claims": [
                {"name": claim.name, "start": f"{claim.start:#x}", "size": claim.size}
                for claim in cmap.claims
            ],
        }
        for key, cmap in registry.items()
    }
    with Path(path).open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")