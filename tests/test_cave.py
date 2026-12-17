"""Cave search, census, claim registry and CLI against synthetic module images.

The synthetic images mimic a MIPS module: big-endian file words, word-aligned,
with the exact encodings the census recognises (lui+offset pairs, j targets,
bare pointer words).
"""

import struct

import pytest

from psxkit import __main__ as cli
from psxkit import cave

LO, HI = 0x80062390, 0x80062410
BASE = 0x80000000


def word(value: int, endian: str = "big") -> bytes:
    """Pack one image word in the given order."""
    return struct.pack(">I" if endian == "big" else "<I", value)


def lui(rt: int, page: int) -> int:
    """`lui rt, page` encoding."""
    return (0x0F << 26) | (rt << 16) | page


def mem(op: int, rt: int, rs: int, imm: int) -> int:
    """A signed-offset memory op encoding."""
    return (op << 26) | (rs << 21) | (rt << 16) | imm


def test_find_zero_runs_reports_maximal_runs_above_min():
    image = (
        word(0x11111111)
        + bytes(10)
        + word(0x22222222)
        + bytes(5)
        + word(0x33333333)
        + bytes(20)
    )
    runs = cave.find_zero_runs(image, 5, base=BASE)
    assert runs == [(BASE + 4, 10), (BASE + 18, 5), (BASE + 27, 20)]


def test_find_zero_runs_drops_short_runs():
    image = bytes(3) + word(7) + bytes(40)
    assert cave.find_zero_runs(image, 32, base=BASE) == [(BASE + 7, 40)]


def test_find_zero_runs_empty_image():
    assert cave.find_zero_runs(b"", 4) == []


def test_census_pointer_word_hits_with_context():
    image = word(0x11111111) + word(LO + 0x20) + word(0x22222222)
    hits = cave.census(image, LO, HI, base=BASE)
    assert len(hits) == 1
    hit = hits[0]
    assert (hit.kind, hit.addr, hit.target) == ("pointer", BASE + 4, LO + 0x20)
    assert hit.context[0] == 0x11111111


def test_census_lui_offset_pair_hits():
    image = word(lui(10, 0x8006)) + word(mem(0x25, 9, 10, 0x23B0))
    hits = cave.census(image, LO, HI, base=BASE)
    assert [(h.kind, h.target) for h in hits] == [("lui_offset", LO + 0x20)]


def test_census_lui_out_of_range_offset_is_silent():
    image = word(lui(10, 0x8006)) + word(mem(0x25, 9, 10, 0x2D78))
    assert cave.census(image, LO, HI, base=BASE) == []


def test_census_lui_separated_by_nops_is_out_of_scope():
    image = word(lui(10, 0x8006)) + bytes(16) + word(mem(0x23, 9, 10, 0x23B0))
    assert cave.census(image, LO, HI, base=BASE) == []


def test_census_jump_target_hits():
    hook_word = (0x02 << 26) | ((LO >> 2) & 0x03FFFFFF)
    image = bytes(4) + word(hook_word)
    hits = cave.census(image, LO, HI, base=BASE)
    assert [(h.kind, h.target) for h in hits] == [("jump", LO)]


def test_census_endian_selects_word_order():
    image = word(LO + 0x20, endian="little")
    assert len(cave.census(image, LO, HI, base=BASE, endian="little")) == 1
    assert cave.census(image, LO, HI, base=BASE, endian="big") == []


def test_cave_map_rejects_overlap_and_keeps_adjacent_claims():
    cmap = cave.CaveMap(BASE, BASE + 0x1000)
    cmap.allocate("a", BASE + 0x100, 0x80)
    cmap.allocate("b", BASE + 0x180, 0x40)
    cmap.allocate("a", BASE + 0x100, 0x80)
    with pytest.raises(cave.CaveError, match="overlaps"):
        cmap.allocate("c", BASE + 0x140, 0x80)
    assert [c.name for c in cmap.claims] == ["a", "b"]


def test_cave_map_rejects_span_violations():
    cmap = cave.CaveMap(BASE, BASE + 0x100)
    with pytest.raises(cave.CaveError, match="leaves"):
        cmap.allocate("a", BASE + 0xC0, 0x80)
    with pytest.raises(cave.CaveError, match="empty"):
        cmap.allocate("b", BASE, 0)


def test_cave_map_same_name_reclaim_records_new_location():
    cmap = cave.CaveMap(BASE, BASE + 0x1000)
    cmap.allocate("a", BASE + 0x100, 0x10)
    cmap.allocate("a", BASE + 0x200, 0x10)
    assert cmap.claims == (cave.CaveClaim("a", BASE + 0x200, 0x10),)
    cmap.allocate("b", BASE + 0x210, 0x10)
    with pytest.raises(cave.CaveError, match="overlaps"):
        cmap.allocate("a", BASE + 0x208, 0x10)


def test_registry_roundtrip_and_missing_file(tmp_path):
    path = tmp_path / "cave_map.json"
    assert cave.load_registry(path) == {}
    cmap = cave.CaveMap(LO - 0x100, LO + 0x1000)
    cmap.allocate("ffwd_skip", LO, 0x80)
    cave.save_registry(path, {"d3:SCUS_941.65": cmap})
    loaded = cave.load_registry(path)
    recorded = loaded["d3:SCUS_941.65"]
    assert recorded.claims == cmap.claims and recorded.span == cmap.span


def test_validate_clean_span_is_ok_and_dirty_span_is_not():
    clean = bytes(0x80)
    report = cave.validate(clean, BASE, 0x80, base=BASE)
    assert report.ok and report.all_zero and not report.references
    dirty = bytes(4) + word(1) + bytes(0x7B)
    assert not cave.validate(dirty, BASE, 0x80, base=BASE).all_zero
    referenced = bytes(4) + word(BASE + 0x10) + bytes(0x7B)
    report = cave.validate(referenced, BASE, 0x80, base=BASE)
    assert not report.ok and len(report.references) == 1


def test_validate_span_outside_image_raises():
    with pytest.raises(cave.CaveError, match="leaves"):
        cave.validate(bytes(8), BASE, 0x10, base=BASE)


def test_cli_find_and_check(tmp_path, capsys):
    image = tmp_path / "mod.bin"
    image.write_bytes(word(8) + bytes(64))
    assert cli.main(["cave", "find", str(image), "--min", "32"]) == 0
    assert "0x00000004 64" in capsys.readouterr().out
    assert cli.main(["cave", "check", str(image), "--start", "4", "--size", "64"]) == 1
    out = capsys.readouterr().out
    assert "all_zero=True" in out and "pointer" in out