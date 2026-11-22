"""The color each project is shown in, the same for each of its tasks.

A project keeps its palette slot while it keeps being shown. A project not seen
before gets the best free slot or, when none is free, the slot of the project
seen longest ago. So the most recently shown projects never share a color, and
a project's color changes only after it has gone unseen for a while. Only the
latest picker gives out slots; the search picker shows the slots projects have.

Each theme has its own palette, ordered best first, and slot i of one is the
same color in spirit as slot i of the other: blue, red, teal and so on. Green
and orange are left out because they show whether a session is busy or idle.
The colors were chosen by eye, not checked for distinctness by any measure.
"""

import json
import os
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
    """Each project's escape sequence, or "" for one not colored, recording them as shown.

    `projects` are in the order shown, so when several are new the first gets
    the best slot. Projects beyond the palette's size are not colored. Two
    pickers refreshing at once can each write the file, and one's record of
    what it showed is then lost; that is harmless.
    """
    palette = [escape(c) for c in PALETTES[_theme()]]
    # Slots beyond the palette are from a longer palette than this one.
    known = {p: k for p, k in _read().items() if k["slot"] < len(palette)}
    shown = [p for p in dict.fromkeys(_repo(p) for p in projects) if p]
    taken = {known[p]["slot"] for p in shown if p in known}
    # Slots free, then those of projects not shown now, seen longest ago first.
    free = [s for s in range(len(palette)) if s not in {k["slot"] for k in known.values()}]
    stale = sorted(
        (k["seen"], k["slot"], p)
        for p, k in known.items()
        if p not in shown and k["slot"] not in taken
    )
    spare = free + [slot for _, slot, _ in stale]
    for p in shown:
        if p not in known:
            if not spare:
                continue
            slot = spare.pop(0)
            for other in [o for o, k in known.items() if k["slot"] == slot]:
                del known[other]
            known[p] = {"slot": slot}
        known[p]["seen"] = now
    _write(known)
    return {p: palette[known[_repo(p)]["slot"]] if _repo(p) in known else "" for p in projects}


def known(projects: list[str]) -> dict[str, str]:
    """Each project's escape sequence if it has a slot, otherwise "", recording nothing.

    For the search picker: its hits span projects not used for months, which
    would otherwise take the slots of projects in use.
    """
    palette = [escape(c) for c in PALETTES[_theme()]]
    slots = {p: k["slot"] for p, k in _read().items() if k["slot"] < len(palette)}
    return {p: palette[slots[_repo(p)]] if _repo(p) in slots else "" for p in projects}


def _repo(project: str) -> str:
    """The project without its task: `temporal` for `temporal:stream`."""
    return project.split(":")[0]


def _theme() -> str:
    try:
        return "dark" if THEME.read_text().strip() == "dark" else "light"
    except OSError:
        return "light"


def _read() -> dict[str, dict[str, int]]:
    try:
        known = json.loads(PATH.read_text())
        return {str(p): {"slot": int(k["slot"]), "seen": int(k["seen"])} for p, k in known.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _write(known: dict[str, dict[str, int]]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    written = PATH.with_suffix(f".{os.getpid()}")
    written.write_text(json.dumps(known))
    written.replace(PATH)
