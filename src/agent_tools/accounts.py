"""What `agent accounts` prints: each identity, its profiles, their accounts, and who
each profile is logged in as now."""

from agent_tools.config import Config, Profile
from agent_tools.harnesses import HARNESSES


def lines(cfg: Config) -> list[str]:
    """An identity's line holds its paths; each of its profiles follows, indented."""
    profiles = [p for identity in cfg.identities.values() for p in identity.profiles]
    widths = (
        max((len(p.name) for p in profiles), default=0),
        max((len(p.harness) for p in profiles), default=0),
    )
    out: list[str] = []
    for identity in cfg.identities.values():
        out.append(f"{identity.name}  {', '.join(str(p) for p in identity.paths)}")
        out += [f"  {_profile(profile, widths)}" for profile in identity.profiles]
    return out


def _profile(profile: Profile, widths: tuple[int, int]) -> str:
    fields = [
        profile.name.ljust(widths[0]),
        profile.harness.ljust(widths[1]),
        *(f"{k}={v}" for k, v in profile.env.items()),
        ", ".join(f"{a.name} ({a.billing})" for a in profile.accounts) or "no accounts",
        _login(profile),
    ]
    return "  ".join(fields)


def _login(profile: Profile) -> str:
    login = HARNESSES[profile.harness].login(profile.env)
    if login is None:
        return f"login unknown: {profile.harness} cannot say"
    if login.org is None:
        return "not logged in"
    who = f" as {login.email}" if login.email else ""
    accounts = [a.name for a in profile.accounts if a.org == login.org]
    if accounts:
        return f"logged in to {' or '.join(accounts)}{who}"
    return f"logged in to org {login.org}{who}, which none of its accounts is in"
