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


def identity(lines: list[str], name: str) -> str:
    [found] = [x for x in lines if x.startswith(name + " ")]
    return found


def row(lines: list[str], identity_name: str, harness: str) -> str:
    """The row for a harness's profile, which is indented under its identity."""
    after = lines[lines.index(identity(lines, identity_name)) + 1 :]
    rows = after[: after.index("")] if "" in after else after
    [found] = [x for x in rows if x.startswith(f"  {harness} ")]
    return found


def test_each_identity_is_shown_with_its_paths_then_a_row_per_harness(
    home: Path,
) -> None:
    lines = accounts(home)
    work, personal = identity(lines, "work"), identity(lines, "personal")
    assert "~/work" in work
    assert "~/personal" in personal and "~/also-personal" in personal
    assert lines.index(work) < lines.index(row(lines, "work", "codex"))
    assert lines.index(row(lines, "work", "codex")) < lines.index(personal)


def test_identities_are_separated_by_a_blank_line(home: Path) -> None:
    lines = accounts(home)
    assert lines[lines.index(identity(lines, "personal")) - 1] == ""


def test_a_row_shows_its_accounts_with_their_billing(home: Path) -> None:
    claude = row(accounts(home), "work", "claude")
    assert "work-subscription (subscription)" in claude
    assert "work-console (api)" in claude


def test_a_row_shows_its_profiles_config_dir_not_the_variable_that_sets_it(
    home: Path,
) -> None:
    claude = row(accounts(home), "personal", "claude")
    assert "~/.claude-personal" in claude
    assert "CLAUDE_CONFIG_DIR" not in claude


def test_a_profile_without_accounts_leaves_the_column_empty(home: Path) -> None:
    codex = row(accounts(home), "work", "codex")
    assert "no accounts" not in codex
    assert codex.split()[0] == "codex"


def test_logged_in_to_one_of_its_accounts_shows_who(home: Path) -> None:
    log_in(home / ".claude.json", WORK_ORG, "dan@work.example")
    assert "✓ dan@work.example" in row(accounts(home), "work", "claude")


def test_logged_in_to_another_org_says_so(home: Path) -> None:
    log_in(home / ".claude.json", OTHER_ORG, "dan@elsewhere.example")
    claude = row(accounts(home), "work", "claude")
    assert "✗ dan@elsewhere.example" in claude
    assert OTHER_ORG in claude


def test_not_logged_in_says_so(home: Path) -> None:
    assert "○ not logged in" in row(accounts(home), "work", "claude")


def test_harnesses_that_cannot_say_who_is_logged_in_are_named_once_in_a_note(
    home: Path,
) -> None:
    lines = accounts(home)
    assert row(lines, "work", "codex").rstrip().endswith("?")
    assert lines[-1] == "? codex cannot say who it is logged in as."


def test_columns_line_up(home: Path) -> None:
    log_in(home / ".claude.json", WORK_ORG, "dan@work.example")
    lines = accounts(home)
    work, personal = row(lines, "work", "claude"), row(lines, "personal", "claude")
    assert work.index("work-subscription") == personal.index("personal-subscription")
    assert work.index("✓") == personal.index("○")


def test_without_a_terminal_there_is_no_color(home: Path) -> None:
    assert not any("\x1b[" in x for x in accounts(home))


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
