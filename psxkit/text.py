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


def align(block: list[str], table: list[str]) -> list[str]:
    """The corpus entries that fill `table`, anchored on their first entry holding text.

    A corpus block usually carries a couple of extra lines around the table's worth of
    entries, and both sides pad unused slots with blank lines - so the padding cannot be
    trusted as the anchor. The window starts wherever it puts the block's first text entry
    on the table's first text slot.

    Raises:
        ValueError: if no window of `len(table)` entries inside the block starts at that
            offset - the corpus and the table disagree on size or on where entries start.
    """
    start = _first_text(block) - _first_text(table)
    if start < 0 or start + len(table) > len(block):
        raise ValueError(
            f"corpus block has {len(block)} entries (first text at {_first_text(block)}), "
            f"table has {len(table)} (first text at {_first_text(table)})"
        )
    return block[start : start + len(table)]


def find(tree: str, name: str) -> str:
    """The one file called `name` anywhere under `tree`.

    Raises:
        ValueError: if no file or more than one file matches.
    """
    hits = [
        os.path.join(root, f)
        for root, _, files in os.walk(tree)
        if (f := name) in files
    ]
    if len(hits) != 1:
        raise ValueError(f"{name}: {len(hits)} matches under {tree}")
    return hits[0]


def apply_mapping(
    tree: str,
    mapping: dict[str, list[str]],
    check: Callable[[str, str], str] | None = None,
    write: bool = False,
) -> list[Row]:
    """Write corpus-shaped replacements through a dump tree and report every change.

    `mapping` maps a dump file's basename to the entries that should occupy its slots.
    `check(before, after)` returns a note for a replacement (empty string when it is fine); a
    line is still applied when `check` complains, the note just records it - the report is where
    a project decides what to fix. Size mismatches are reported per file, never applied.

    Returns rows of `(file, index, before, after, note)`; `index` is empty for the
    size-mismatch rows.
    """
    rows: list[Row] = []
    for name, block in sorted(mapping.items()):
        path = find(tree, name)
        old = read_dump(path)
        try:
            new = align(block, old)
        except ValueError as e:
            rows.append((name, "", "", "", str(e)))
            continue
        for i, (before, after) in enumerate(zip(old, new)):
            if after == before:
                continue
            rows.append((name, i, before, after, check(before, after) if check else ""))
        if write:
            write_dump(path, new)
    return rows


def report(rows: list[Row], path: str) -> None:
    """Write the `apply_mapping` rows as TSV (header included)."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("file\tindex\tbefore\tafter\tnote\n")
        f.writelines("\t".join(str(x) for x in row) + "\n" for row in rows)
