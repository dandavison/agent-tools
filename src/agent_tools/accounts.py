"""What `agent accounts` prints: each identity, its profiles, their accounts, and who
each profile is logged in as now."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_tools.config import Account, Config, Profile
from agent_tools.harnesses import HARNESSES, Login

BOLD, DIM, RESET = "\x1b[1m", "\x1b[2m", "\x1b[0m"
GREEN, YELLOW, RED = "\x1b[32m", "\x1b[33m", "\x1b[31m"


def data(cfg: Config) -> dict[str, Any]:
    """Everything `lines` shows, for --json. A login is null where the harness cannot
    tell who it is logged in as."""
    return {
        "identities": [
            {
                "name": identity.name,
                "paths": [str(p) for p in identity.paths],
                "profiles": [_profile_data(p) for p in identity.profiles],
            }
            for identity in cfg.identities.values()
        ]
    }


def _profile_data(profile: Profile) -> dict[str, Any]:
    login = _login(profile)
    return {
        "name": profile.name,
        "harness": profile.harness,
        "env": profile.env,
        "accounts": [
            {"name": a.name, "provider": a.provider, "billing": a.billing, "org": a.org}
            for a in profile.accounts
        ],
        "login": None
        if login is None
        else {
            "store": str(login.store),
            "org": login.org,
            "email": login.email,
            "accounts": [a.name for a in _logged_in_to(profile, login)],
        },
    }


Paint = Callable[[str, str], str]
# Text, and the style it is painted in ("" for none). Text is padded before painting,
# so that escape sequences do not upset the columns.
Cell = tuple[str, str]


def lines(cfg: Config, color: bool) -> list[str]:
    """Each identity, with its paths, then a row per profile: the harness, its accounts,
    who it is logged in as, and its config dir. A blank line separates identities, and a
    note at the end names the harnesses that cannot say who they are logged in as."""
    paint = _painter(color)
    rows = {
        identity.name: [_row(profile) for profile in identity.profiles]
        for identity in cfg.identities.values()
    }
    widths = [
        max((len(row[i][0]) for rs in rows.values() for row in rs), default=0)
        for i in range(3)
    ]
    out: list[str] = []
    for identity in cfg.identities.values():
        if out:
            out.append("")
        paths = "  ".join(_home(p) for p in identity.paths)
        out.append(f"{paint(BOLD, identity.name)}  {paint(DIM, paths)}")
        for row in rows[identity.name]:
            cells = [
                paint(style, text.ljust(widths[i]) if i < 3 else text)
                for i, (text, style) in enumerate(row)
            ]
            out.append(("  " + "  ".join(cells)).rstrip())
    unknown = list(
        dict.fromkeys(
            p.harness
            for identity in cfg.identities.values()
            for p in identity.profiles
            if _login(p) is None
        )
    )
    if unknown:
        they = "it is" if len(unknown) == 1 else "they are"
        names = (
            unknown[0]
            if len(unknown) == 1
            else f"{', '.join(unknown[:-1])} and {unknown[-1]}"
        )
        out += ["", paint(DIM, f"? {names} cannot say who {they} logged in as.")]
    return out


def _row(profile: Profile) -> list[Cell]:
    accounts = ", ".join(f"{a.name} ({a.billing})" for a in profile.accounts)
    config_dirs = "  ".join(_home(Path(v)) for v in profile.env.values())
    return [
        (profile.harness, ""),
        (accounts, ""),
        _login_cell(profile),
        (config_dirs, DIM),
    ]


def _login_cell(profile: Profile) -> Cell:
    login = _login(profile)
    if login is None:
        return ("?", DIM)
    if login.org is None:
        return ("○ not logged in", YELLOW)
    if _logged_in_to(profile, login):
        return (f"✓ {login.email or 'logged in'}", GREEN)
    who = f"{login.email}, " if login.email else ""
    return (f"✗ {who}org {login.org}, none of its accounts", RED)


def _login(profile: Profile) -> Login | None:
    return HARNESSES[profile.harness].login(profile.env)


def _logged_in_to(profile: Profile, login: Login) -> list[Account]:
    return [a for a in profile.accounts if login.org and a.org == login.org]


def _home(path: Path) -> str:
    home = Path(os.environ.get("HOME", Path.home()))
    if path == home or home in path.parents:
        return "~" + str(path)[len(str(home)) :]
    return str(path)


def _painter(color: bool) -> Paint:
    def paint(style: str, text: str) -> str:
        return f"{style}{text}{RESET}" if color else text

    return paint
