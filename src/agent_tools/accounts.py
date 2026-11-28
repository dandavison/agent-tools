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


def lines(cfg: Config, color: bool) -> list[str]:
    """An identity's line holds its paths; its profiles follow in aligned columns, each
    with its settings on the lines after it. A blank line separates identities."""
    paint = _painter(color)
    profiles = [p for identity in cfg.identities.values() for p in identity.profiles]
    name_width = max((len(p.name) for p in profiles), default=0)
    harness_width = max((len(p.harness) for p in profiles), default=0)
    accounts_width = max((len(_accounts(p)) for p in profiles), default=0)
    settings_indent = " " * (2 + name_width + 2)
    out: list[str] = []
    for identity in cfg.identities.values():
        if out:
            out.append("")
        paths = "  ".join(_home(p) for p in identity.paths)
        out.append(f"{paint(BOLD, identity.name)}  {paint(DIM, paths)}")
        for profile in identity.profiles:
            accounts = _accounts(profile).ljust(accounts_width)
            out.append(
                "  "
                + "  ".join(
                    [
                        profile.name.ljust(name_width),
                        paint(DIM, profile.harness.ljust(harness_width)),
                        paint(DIM, accounts) if not profile.accounts else accounts,
                        _login_text(profile, paint),
                    ]
                )
            )
            out += [
                settings_indent + paint(DIM, f"{k}={_home(Path(v))}")
                for k, v in profile.env.items()
            ]
    return out


def _accounts(profile: Profile) -> str:
    return (
        ", ".join(f"{a.name} ({a.billing})" for a in profile.accounts) or "no accounts"
    )


Paint = Callable[[str, str], str]


def _login_text(profile: Profile, paint: Paint) -> str:
    login = _login(profile)
    if login is None:
        return paint(DIM, f"? login unknown: {profile.harness} cannot say")
    if login.org is None:
        return paint(YELLOW, "○ not logged in")
    who = f" as {login.email}" if login.email else ""
    if accounts := _logged_in_to(profile, login):
        names = " or ".join(a.name for a in accounts)
        return paint(GREEN, "✓") + f" logged in to {names}{who}"
    return paint(
        RED, f"✗ logged in to org {login.org}{who}, which none of its accounts is in"
    )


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
