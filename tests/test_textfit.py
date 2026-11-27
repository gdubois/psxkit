"""Word wrap against a pixel box, and box calibration from content that already fits."""

from psxkit import textfit


def test_wrap_breaks_at_word_boundaries_up_to_the_box() -> None:
    tokens = [("Ab", 100), ("Cd", 100), ("Ef", 100)]
    fit = textfit.wrap(tokens, box=210, space=10)
    assert fit.lines == ["Ab Cd", "Ef"]
    assert fit.widest == 210
    assert fit.too_wide == []


def test_wrap_starts_a_new_line_before_the_box_overflows() -> None:
    tokens = [("Ab", 100), ("Cd", 100), ("Ef", 100)]
    assert textfit.wrap(tokens, box=209, space=10).lines == ["Ab", "Cd", "Ef"]


def test_wrap_reports_a_token_wider_than_the_box_and_still_places_it() -> None:
    fit = textfit.wrap([("Wide", 300), ("word", 40)], box=200, space=10)
    assert fit.too_wide == [("Wide", 300)]
    assert fit.lines == ["Wide", "word"]


def test_wrap_of_nothing_is_empty() -> None:
    assert textfit.wrap([], box=100) == textfit.Fit([], 0, [])


def test_wrap_without_a_separator_width_packs_tokens() -> None:
    assert textfit.wrap([("Ab", 60), ("Cd", 60)], box=120).lines == ["Ab Cd"]


def test_box_for_never_narrows_below_the_widest_word() -> None:
    assert textfit.box_for([[("Wide", 300), ("a", 10)]], lines=2) == 300


def test_box_for_honours_word_boundaries() -> None:
    # 130 fits in 2 lines ("Ab Cd" / "Ef"); 129 forces each word onto its own line
    strings = [[("Ab", 60), ("Cd", 60), ("Ef", 60)]]
    assert textfit.box_for(strings, lines=2, space=10) == 130
    assert textfit.box_for(strings, lines=1, space=10) == 200


def test_box_for_takes_the_widest_string() -> None:
    short = [("Ab", 60)]
    long = [("Ab", 60), ("Cd", 60), ("Ef", 60)]
    assert textfit.box_for([short, long], lines=2, space=10) == 130


def test_box_for_has_nothing_to_measure() -> None:
    assert textfit.box_for([], lines=2) == 0
    assert textfit.box_for([[]], lines=2) == 0
    assert textfit.box_for([[("Ab", 60)]], lines=0) == 0
