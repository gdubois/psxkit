"""Dump-tree/corpus text tools: section parsing, anchored alignment, and the apply report."""

import pytest

from psxkit import text


def test_corpus_splits_on_headers_and_keeps_the_header_text(tmp_path) -> None:
    path = tmp_path / "Kernel2.txt"
    path.write_text(
        "\ufeff# Item names\nPotion\n\n# Weapon names\nBroadside\n", encoding="utf-8"
    )
    got = text.corpus(str(path))
    assert got == {"# Item names": ["Potion", ""], "# Weapon names": ["Broadside"]}


def test_corpus_keeps_lines_before_the_first_header_under_empty_key(tmp_path) -> None:
    path = tmp_path / "c.txt"
    path.write_text("loose\n# S\nbody\n", encoding="utf-8")
    assert text.corpus(str(path)) == {"": ["loose"], "# S": ["body"]}


def test_align_anchors_on_the_first_entry_holding_text() -> None:
    # the block carries a spare blank line the table does not have
    block = ["", "Potion", "Hi-Potion", "X-Potion", ""]
    assert text.align(block, ["Potion", "", "Ether"]) == [
        "Potion",
        "Hi-Potion",
        "X-Potion",
    ]


def test_align_keeps_padded_tables_padded() -> None:
    # unused slots padded on both sides: the padding lines the two up
    table = ["", "", "", "Absorbs Fire", "A luxurious-looking timepiece", ""]
    block = ["", "", "", "Absorbs Fire", "A luxurious-looking timepiece", "", "junk"]
    assert text.align(block, table) == table


def test_align_refuses_a_block_shorter_than_the_table() -> None:
    with pytest.raises(ValueError) as e:
        text.align(["Potion"], ["Potion", "Hi-Potion", "X-Potion"])
    assert "table has 3" in str(e.value)


def test_align_refuses_padding_that_does_not_line_up() -> None:
    # the block's text starts earlier than the table's: entries would shift onto wrong slots
    with pytest.raises(ValueError) as e:
        text.align(["", "First", "Second"], ["", "", "Third", "Fourth"])
    assert "first text at" in str(e.value)


def make_tree(tmp_path, name: str, lines: list[str]):
    sub = tmp_path / "kernel"
    sub.mkdir(exist_ok=True)
    (sub / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(tmp_path)


def test_apply_replaces_by_index_and_reports_only_changes(tmp_path) -> None:
    tree = make_tree(tmp_path, "item.txt", ["Potion", "", "Ether"])
    notes = []

    def check(before: str, after: str) -> str:
        notes.append((before, after))
        return "wide" if len(after) > 8 else ""

    rows = text.apply_mapping(
        tree, {"kernel/item.txt": ["", "Potion", "Hi-Potion", "X-Potion"]}, check
    )
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [
        ("kernel/item.txt", 1, "", "Hi-Potion", "wide"),
        ("kernel/item.txt", 2, "Ether", "X-Potion", ""),
    ]
    assert notes == [("", "Hi-Potion"), ("Ether", "X-Potion")]
    # report-only by default: the file still holds the old entries
    assert (tmp_path / "kernel" / "item.txt").read_text(
        encoding="utf-8"
    ) == "Potion\n\nEther\n"


def test_apply_write_rewrites_the_dump(tmp_path) -> None:
    tree = make_tree(tmp_path, "item.txt", ["Potion", "", "Ether"])
    text.apply_mapping(
        tree, {"kernel/item.txt": ["Potion", "Hi-Potion", "X-Potion"]}, write=True
    )
    assert text.read_dump(str(tmp_path / "kernel" / "item.txt")) == [
        "Potion",
        "Hi-Potion",
        "X-Potion",
    ]


def test_apply_reports_an_alignment_failure_without_touching_the_file(tmp_path) -> None:
    tree = make_tree(tmp_path, "item.txt", ["Potion", "Hi-Potion", "X-Potion"])
    rows = text.apply_mapping(tree, {"kernel/item.txt": ["Potion"]}, write=True)
    assert len(rows) == 1 and rows[0][0] == "kernel/item.txt" and rows[0][1] == ""
    assert "table has 3" in rows[0][4]
    assert text.read_dump(str(tmp_path / "kernel" / "item.txt"))[2] == "X-Potion"


def test_apply_names_are_relative_to_the_tree(tmp_path) -> None:
    tree = make_tree(tmp_path, "item.txt", ["Potion"])
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "item.txt").write_text("x\n", encoding="utf-8")
    # a bare basename is ambiguous in a full dump tree, so it has to be spelled out
    with pytest.raises(FileNotFoundError):
        text.apply_mapping(tree, {"item.txt": ["Remedy"]})
    rows = text.apply_mapping(tree, {"other/item.txt": ["Remedy"]}, write=True)
    assert [r[2:4] for r in rows] == [("x", "Remedy")]


def test_report_writes_the_rows_as_tsv(tmp_path) -> None:
    out = tmp_path / "r.tsv"
    text.report([("kernel/item.txt", 1, "Potion", "Hi-Potion", "wide")], str(out))
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "file\tindex\tbefore\tafter\tnote"
    assert lines[1] == "kernel/item.txt\t1\tPotion\tHi-Potion\twide"
