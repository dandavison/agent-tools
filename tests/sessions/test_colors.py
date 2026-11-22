"""Project colors: which color each project is shown in, and that it stays the same."""

from pathlib import Path

import pytest

from agent_sessions import colors

LIGHT = [colors.escape(c) for c in colors.PALETTES["light"]]
DARK = [colors.escape(c) for c in colors.PALETTES["dark"]]
SIZE = len(LIGHT)


@pytest.fixture
def theme() -> Path:
    return colors.THEME


def test_the_palettes_are_the_same_size_and_have_no_repeats() -> None:
    assert len(DARK) == SIZE
    assert len(set(LIGHT)) == SIZE and len(set(DARK)) == SIZE


def test_projects_first_seen_together_get_the_best_colors_in_order() -> None:
    assert colors.assign(["a", "b", "c"], now=1) == {"a": LIGHT[0], "b": LIGHT[1], "c": LIGHT[2]}


def test_a_project_keeps_its_color() -> None:
    colors.assign(["a", "b"], now=1)
    assert colors.assign(["b"], now=2) == {"b": LIGHT[1]}
    assert colors.assign(["c", "b", "a"], now=3) == {"c": LIGHT[2], "b": LIGHT[1], "a": LIGHT[0]}


def test_a_project_seen_once_is_counted_once() -> None:
    assert colors.assign(["a", "a", "b"], now=1) == {"a": LIGHT[0], "b": LIGHT[1]}


def test_a_new_project_takes_the_color_of_the_project_seen_longest_ago() -> None:
    names = [f"p{i}" for i in range(SIZE)]
    for when, name in enumerate(names):
        colors.assign([name], now=when)
    colors.assign(["p0"], now=SIZE)
    assert colors.assign(["new"], now=SIZE + 1) == {"new": LIGHT[1]}
    assert colors.assign(["p0"], now=SIZE + 2) == {"p0": LIGHT[0]}


def test_projects_shown_together_never_share_a_color() -> None:
    names = [f"p{i}" for i in range(SIZE)]
    colors.assign(names, now=1)
    shown = colors.assign(["new", *names[1:]], now=2)
    assert len(set(shown.values())) == SIZE


def test_projects_beyond_the_palette_are_not_colored() -> None:
    names = [f"p{i}" for i in range(SIZE + 1)]
    shown = colors.assign(names, now=1)
    assert shown[names[-1]] == "" and len(set(shown.values())) == SIZE + 1


def test_a_project_and_its_tasks_share_a_color() -> None:
    assert colors.assign(["temporal:stream", "agent-tools", "temporal"], now=1) == {
        "temporal:stream": LIGHT[0],
        "agent-tools": LIGHT[1],
        "temporal": LIGHT[0],
    }
    assert colors.known(["temporal:other"]) == {"temporal:other": LIGHT[0]}


def test_no_project_is_not_colored() -> None:
    assert colors.assign([""], now=1) == {"": ""}


def test_projects_can_be_looked_up_without_being_given_colors_or_counted_as_seen() -> None:
    for when in range(SIZE):
        colors.assign([f"p{when}"], now=when)
    assert colors.known(["p0", "new"]) == {"p0": LIGHT[0], "new": ""}
    assert colors.assign(["new"], now=SIZE) == {"new": LIGHT[0]}


def test_the_dark_theme_uses_the_dark_palette_in_the_same_places(theme: Path) -> None:
    colors.assign(["a", "b"], now=1)
    theme.write_text("dark\n")
    assert colors.assign(["b", "a"], now=2) == {"b": DARK[1], "a": DARK[0]}


def test_without_a_theme_the_light_palette_is_used(theme: Path) -> None:
    theme.unlink()
    assert colors.assign(["a"], now=1) == {"a": LIGHT[0]}


def test_an_unreadable_colors_file_starts_again() -> None:
    colors.PATH.write_text("not json")
    assert colors.assign(["a"], now=1) == {"a": LIGHT[0]}
