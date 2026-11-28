"""What `agent accounts` prints: each identity, its profiles, their accounts, and who
each profile is logged in as now."""

import os
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from agent_tools.config import Account, Config, Profile
from agent_tools.harnesses import HARNESSES, Login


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


HEADER = ("Harness", "Account", "Logged in as", "Config dir")


def render(cfg: Config, console: Console) -> None:
    """A table per identity, titled with its name and paths, with a row per profile: the
    harness, its accounts, who it is logged in as, and its config dir. Columns are as
    wide in every table, so that the tables line up. A note at the end names the
    harnesses that cannot say who they are logged in as."""
    rows = {
        identity.name: [_row(profile) for profile in identity.profiles]
        for identity in cfg.identities.values()
    }
    widths = [
        max([len(HEADER[i]), *(len(r[i].plain) for rs in rows.values() for r in rs)])
        for i in range(len(HEADER))
    ]
    for identity in cfg.identities.values():
        title = Text(identity.name, style="bold")
        title.append("  " + "  ".join(_home(p) for p in identity.paths), style="dim")
        console.print(title)
        table = Table(box=box.ROUNDED, header_style="bold")
        for header, width in zip(HEADER, widths, strict=True):
            table.add_column(header, min_width=width, no_wrap=True)
        for row in rows[identity.name]:
            table.add_row(*row)
        console.print(table)
        console.print()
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
        console.print(f"? {names} cannot say who {they} logged in as.", style="dim")


def _row(profile: Profile) -> list[Text]:
    accounts = ", ".join(f"{a.name} ({a.billing})" for a in profile.accounts)
    config_dirs = "  ".join(_home(Path(v)) for v in profile.env.values())
    return [
        Text(profile.harness),
        Text(accounts),
        _login_text(profile),
        Text(config_dirs, style="dim"),
    ]


def _login_text(profile: Profile) -> Text:
    login = _login(profile)
    if login is None:
        return Text("?", style="dim")
    if login.org is None:
        return Text("○ not logged in", style="yellow")
    if _logged_in_to(profile, login):
        return Text(f"✓ {login.email or 'logged in'}", style="green")
    who = f"{login.email}, " if login.email else ""
    return Text(f"✗ {who}org {login.org}, none of its accounts", style="red")


def _login(profile: Profile) -> Login | None:
    return HARNESSES[profile.harness].login(profile.env)


def _logged_in_to(profile: Profile, login: Login) -> list[Account]:
    return [a for a in profile.accounts if login.org and a.org == login.org]


def _home(path: Path) -> str:
    home = Path(os.environ.get("HOME", Path.home()))
    if path == home or home in path.parents:
        return "~" + str(path)[len(str(home)) :]
    return str(path)
