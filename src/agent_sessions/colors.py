"""The color each project is shown in.

A project keeps its palette slot while it keeps being shown. A project not seen
before gets the best free slot or, when none is free, the slot of the project
seen longest ago. So the most recently shown projects never share a color, and
a project's color changes only after it has gone unseen for a while.

Each theme has its own palette, ordered best first, and slot i of one is the
same color in spirit as slot i of the other: blue, red, teal and so on. Green
and orange are left out because they show whether a session is busy or idle.
The colors were chosen by eye, not checked for distinctness by any measure.
"""

from pathlib import Path

from agent_sessions import db

# Each project's slot and when it was last shown, as JSON.
PATH = db.DB_PATH.parent / "colors.json"
# Written by my `theme` command: "light" or "dark".
THEME = Path.home() / "devenv" / "dotfiles" / "theme-current"

PALETTES = {
    "light": ["0550ae", "cf222e", "1b7c83", "a626a4", "6639ba", "bf3989", "8a4600"],
    "dark": ["6cb6ff", "ff7b72", "56d4dd", "dd7bdd", "b392f0", "ff9bce", "d4a373"],
}


def escape(color: str) -> str:
    """The escape sequence that sets the foreground to `color`, given as hex."""
    r, g, b = (int(color[i : i + 2], 16) for i in (0, 2, 4))
    return f"\x1b[38;2;{r};{g};{b}m"


def assign(projects: list[str], now: int) -> dict[str, str]:
    """Each project's escape sequence, or "" for one not colored, recording them as shown."""
    raise NotImplementedError
