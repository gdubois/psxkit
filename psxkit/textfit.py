r"""Measuring text against a fixed drawing box: where the breaks land and what cannot fit.

A PS1 menu or dialog draws a string into a box of a fixed pixel width and a fixed number of
lines. The text engine fills lines greedily at word boundaries, and a string that needs more
lines than the box has runs into whatever is drawn under it. `wrap` returns the lines, the
widest of them, and the single tokens that are wider than the box by themselves (those cannot
be broken at all). `box_for` calibrates the box from content that is already known to be drawn
correctly: the narrowest box in which every existing string still fits in the box's line count.
That is the calibration to trust when nothing documents the box - it can over-report an overflow
for a human to review, but it cannot miss one, because the existing content proves the real box
is at least that wide.

How wide a glyph is stays with the project: the caller measures its own font and hands in token
widths, so this module never reads a disc.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple


class Fit(NamedTuple):
    """The box result: the lines as drawn, the widest one, and the unbreakable tokens."""

    lines: list[str]
    widest: int
    too_wide: list[tuple[str, int]]


def wrap(tokens: Sequence[tuple[str, int]], box: int, space: int = 0) -> Fit:
    """Greedy word wrap of `(text, px)` tokens into a `box` pixel wide line.

    `space` is the pixel width of the separator between tokens on one line; the returned
    lines join the tokens with a plain space for reading, their widths are computed from
    `space`, not from the character.
    """
    lines: list[str] = []
    widths: list[int] = []
    current: list[str] = []
    current_width = 0
    too_wide: list[tuple[str, int]] = []
    for token, px in tokens:
        if px > box:
            too_wide.append((token, px))
        add = px if not current else space + px
        if current and current_width + add > box:
            lines.append(" ".join(current))
            widths.append(current_width)
            current, current_width = [token], px
        else:
            current.append(token)
            current_width += add
    if current:
        lines.append(" ".join(current))
        widths.append(current_width)
    return Fit(lines, max(widths, default=0), too_wide)


def box_for(
    strings: Sequence[Sequence[tuple[str, int]]], lines: int, space: int = 0
) -> int:
    """The narrowest box in which every string wraps into at most `lines` lines.

    Word boundaries count, so this is tighter than dividing a string's total width by the
    line count. Given content known to be drawn correctly in `lines` lines, the result is a
    lower bound on the real drawing box: the real box is at least this wide, so a string this
    says does not fit is worth review, while one it says fits does fit at that width. `wrap`
    at the returned width shows where the breaks land.
    """
    if lines < 1:
        return 0
    drawn = [tokens for tokens in strings if tokens]
    if not drawn:
        return 0
    low = max(px for tokens in drawn for _, px in tokens)
    high = max(
        sum(px for _, px in tokens) + space * (len(tokens) - 1) for tokens in drawn
    )
    while low < high:
        mid = (low + high) // 2
        if all(len(wrap(tokens, mid, space).lines) <= lines for tokens in drawn):
            high = mid
        else:
            low = mid + 1
    return low
