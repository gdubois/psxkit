r"""Line-oriented translation dumps: one entry per line, the line index is the table slot.

A *dump tree* is the layout the FF7 text tools use: a directory of `.txt` files, one per text
table or script, one entry per line, an empty line meaning an unused slot. A *corpus* is the
other shape - one file holding several whole tables under `# section` headers. `corpus` reads
that, `align` lines a block up with the table it belongs to without guessing: leading blank
padding is dropped, and a block shorter than the table is an error rather than a silent
truncation. `apply` writes a mapping through a dump tree and reports every change; pass
`check` to validate a candidate line with project-specific rules (charset, encoding, width),
so a report shows what would break before anything is committed to the disc.

Nothing here knows about games: the table names, encodings and width limits stay in the
project that uses the kit.
"""

from __future__ import annotations

import os
from collections.abc import Callable

Row = tuple[str, int | str, str, str, str]  # `index` is "" for the size-mismatch rows


def read_dump(path: str) -> list[str]:
    """Dump file as one string per entry (trailing newline ignored)."""
    with open(path, encoding="utf-8-sig") as f:
        return f.read().splitlines()


def write_dump(path: str, lines: list[str]) -> None:
    """Write entries back, one per line, LF-terminated."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def corpus(path: str, header: str = "#") -> dict[str, list[str]]:
    """A corpus file split into `{header line: [lines]}`.

    Lines before the first header land under the empty-string key. The header character
    itself is kept in the key so a caller can match on the exact section name.
    """
    out: dict[str, list[str]] = {}
    key = ""
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if line.startswith(header):
                key = line
                out.setdefault(key, [])
            else:
                out.setdefault(key, []).append(line)
    return out


def _first_text(lines: list[str]) -> int:
    """Index of the first entry holding text (`len(lines)` when every entry is blank)."""
    return next((i for i, line in enumerate(lines) if line.strip()), len(lines))


def window(block: list[str], start: int, n: int) -> list[str]:
    """`block[start : start + n]`.

    Raises:
        ValueError: if that window is not inside the block.
    """
    if start < 0 or start + n > len(block):
        raise ValueError(
            f"corpus block holds {len(block)} entries; cannot take {n} from index {start}"
        )
    return block[start : start + n]


def align(block: list[str], table: list[str]) -> list[str]:
    """The corpus entries that fill `table`, anchored on their first entry holding text.

    A corpus block usually carries a couple of extra lines around the table's worth of
    entries, and both sides pad unused slots with blank lines - so the padding cannot be
    trusted as the anchor. The window starts wherever it puts the block's first text entry
    on the table's first text slot. Where that is not the right anchor (a description table
    whose padding says nothing about where its entries start), pass `anchors` to
    `apply_mapping` to reuse the offset of the companion table instead.
    """
    return window(block, _first_text(block) - _first_text(table), len(table))


def apply_mapping(
    tree: str,
    mapping: dict[str, list[str]],
    check: Callable[[str, str, str], str] | None = None,
    write: bool = False,
    anchors: dict[str, str] | None = None,
) -> list[Row]:
    """Write corpus-shaped replacements through a dump tree and report every change.

    `mapping` maps each dump file (path relative to `tree`) to the entries that should occupy
    its slots. `anchors` maps a file to another mapped file whose alignment offset is reused:
    a table of descriptions can be padded so that its own first entry says nothing about where
    the entries belong, while the table of names beside it still does.
    `check(file, before, after)` returns a note for a replacement (empty string when it is
    fine); a line is still applied when `check` complains, the note just records it - the report
    is where a project decides what to fix. A note that starts with "!" vetoes the replacement:
    the row is still reported, and the entry keeps what the tree already had.
    a blank corpus entry never overwrites text: in this format blank means an unused slot, not
    "erase this one".

    Returns rows of `(file, index, before, after, note)`; `index` is empty for the
    alignment-failure rows.
    """
    rows: list[Row] = []
    for name, block in sorted(mapping.items()):
        path = os.path.join(tree, name)
        old = read_dump(path)
        anchor = (anchors or {}).get(name)
        try:
            if anchor is None:
                new = align(block, old)
            else:
                anchor_table = read_dump(os.path.join(tree, anchor))
                start = _first_text(mapping[anchor]) - _first_text(anchor_table)
                new = window(block, start, len(old))
        except ValueError as e:
            rows.append((name, "", "", "", str(e)))
            continue
        out = [
            after if after.strip() or not before.strip() else before
            for before, after in zip(old, new)
        ]
        for i, (before, after) in enumerate(zip(old, out)):
            if after == before:
                continue
            note = check(name, before, after) if check else ""
            if note.startswith("!"):  # vetoed: keep the existing entry
                out[i] = before
            rows.append((name, i, before, after, note))
        if write:
            write_dump(path, out)
    return rows


def report(rows: list[Row], path: str) -> None:
    """Write the `apply_mapping` rows as TSV (header included)."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("file\tindex\tbefore\tafter\tnote\n")
        f.writelines("\t".join(str(x) for x in row) + "\n" for row in rows)
