"""Tests for agent accounts: the identities, profiles and accounts configured, and who
each profile is logged in as."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

AGENT = Path(sys.executable).parent / "agent"
WORK_ORG = "11111111-1111-1111-1111-111111111111"
PERSONAL_ORG = "22222222-2222-2222-2222-222222222222"
OTHER_ORG = "33333333-3333-3333-3333-333333333333"

CONFIG = """
[identities.work]
paths = ["ROOT/work"]
profiles = ["claude", "codex"]

[identities.personal]
paths = ["ROOT/personal", "ROOT/also-personal"]
profiles = ["claude-personal"]

[profiles.claude]
harness = "claude"
accounts = ["work-subscription", "work-console"]

[profiles.claude-personal]
harness = "claude"
accounts = ["personal-subscription"]
env = { CLAUDE_CONFIG_DIR = "~/.claude-personal" }

[profiles.codex]
harness = "codex"

[accounts.work-subscription]
provider = "anthropic"
billing = "subscription"

[accounts.work-console]
provider = "anthropic"
billing = "api"

[accounts.personal-subscription]
provider = "anthropic"
billing = "subscription"

[[models]]
name = "opus"
harness = "claude"
model = "claude-opus-5-5"
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    text = CONFIG.replace("ROOT", str(tmp_path))
    for account, org in [
        ("work-subscription", WORK_ORG),
        ("personal-subscription", PERSONAL_ORG),
    ]:
        text = text.replace(
            f"[accounts.{account}]\n", f'[accounts.{account}]\norg = "{org}"\n'
        )
    (tmp_path / "agent-models.toml").write_text(text)
    (tmp_path / ".claude-personal").mkdir()
    return tmp_path


def log_in(store: Path, org: str, email: str) -> None:
    store.write_text(
        json.dumps({"oauthAccount": {"organizationUuid": org, "emailAddress": email}})
    )


def accounts(home: Path, *args: str) -> list[str]:
    result = subprocess.run(
        [str(AGENT), "accounts", *args],
        capture_output=True,
        check=True,
        text=True,
        env={
            **os.environ,
            "AGENT_MODELS": str(home / "agent-models.toml"),
            "HOME": str(home),
        },
    )
    return result.stdout.splitlines()


def line(lines: list[str], start: str) -> str:
    """The line for an identity, or for a profile, which is indented under its identity."""
    [found] = [
        x for x in lines if x.strip().startswith(start + " ") or x.strip() == start
    ]
    return found


def test_each_identity_is_shown_with_its_paths_then_its_profiles(home: Path) -> None:
    lines = accounts(home)
    work, personal = line(lines, "work"), line(lines, "personal")
    assert "~/work" in work
    assert "~/personal" in personal and "~/also-personal" in personal
    assert lines.index(work) < lines.index(line(lines, "codex")) < lines.index(personal)


def test_identities_are_separated_by_a_blank_line(home: Path) -> None:
    lines = accounts(home)
    assert lines[lines.index(line(lines, "personal")) - 1] == ""


def test_profile_columns_line_up(home: Path) -> None:
    lines = accounts(home)
    rows = [
        (line(lines, "claude"), "work-subscription"),
        (line(lines, "codex"), "no accounts"),
        (line(lines, "claude-personal"), "personal-subscription"),
    ]
    assert len({row.index(accounts) for row, accounts in rows}) == 1


def test_without_a_terminal_there_is_no_color(home: Path) -> None:
    assert not any("\x1b[" in x for x in accounts(home))


def test_a_profile_shows_its_harness_its_settings_and_its_accounts_with_their_billing(
    home: Path,
) -> None:
    lines = accounts(home)
    claude = line(lines, "claude")
    assert (
        "work-subscription (subscription)" in claude and "work-console (api)" in claude
    )
    personal = line(lines, "claude-personal")
    assert "personal-subscription (subscription)" in personal
    # A profile's settings go on the lines after it, indented further.
    setting = lines[lines.index(personal) + 1]
    assert setting.strip() == "CLAUDE_CONFIG_DIR=~/.claude-personal"
    assert len(setting) - len(setting.lstrip()) > len(personal) - len(personal.lstrip())


def test_a_claude_profile_logged_in_to_one_of_its_accounts_says_which(
    home: Path,
) -> None:
    log_in(home / ".claude.json", WORK_ORG, "dan@work.example")
    login = line(accounts(home), "claude")
    assert "logged in to work-subscription as dan@work.example" in login


def test_a_claude_profile_logged_in_to_another_org_says_so(home: Path) -> None:
    log_in(home / ".claude.json", OTHER_ORG, "dan@elsewhere.example")
    login = line(accounts(home), "claude")
    assert f"logged in to org {OTHER_ORG} as dan@elsewhere.example" in login
    assert "none of its accounts" in login


def test_a_claude_profile_without_a_login_says_so(home: Path) -> None:
    assert "not logged in" in line(accounts(home), "claude")


def test_a_profile_whose_harness_cannot_say_who_it_is_logged_in_as_says_that(
    home: Path,
) -> None:
    assert "login unknown" in line(accounts(home), "codex")


def test_json_holds_each_identity_its_profiles_their_accounts_and_logins(
    home: Path,
) -> None:
    log_in(home / ".claude.json", WORK_ORG, "dan@work.example")
    data = json.loads("\n".join(accounts(home, "--json")))
    work, personal = data["identities"]
    assert work["name"] == "work"
    assert work["paths"] == [str(home / "work")]
    claude, _ = work["profiles"]
    assert claude == {
        "name": "claude",
        "harness": "claude",
        "env": {},
        "accounts": [
            {
                "name": "work-subscription",
                "provider": "anthropic",
                "billing": "subscription",
                "org": WORK_ORG,
            },
            {
                "name": "work-console",
                "provider": "anthropic",
                "billing": "api",
                "org": None,
            },
        ],
        "login": {
            "store": str(home / ".claude.json"),
            "org": WORK_ORG,
            "email": "dan@work.example",
            "accounts": ["work-subscription"],
        },
    }
    assert personal["profiles"][0]["env"] == {
        "CLAUDE_CONFIG_DIR": str(home / ".claude-personal")
    }


def test_json_login_is_null_when_the_harness_cannot_say(home: Path) -> None:
    data = json.loads("\n".join(accounts(home, "--json")))
    assert data["identities"][0]["profiles"][1]["login"] is None


def test_json_login_without_a_login_has_no_org(home: Path) -> None:
    data = json.loads("\n".join(accounts(home, "--json")))
    login = data["identities"][0]["profiles"][0]["login"]
    assert (login["org"], login["email"], login["accounts"]) == (None, None, [])
