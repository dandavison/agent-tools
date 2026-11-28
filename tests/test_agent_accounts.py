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


HEADER = ["Harness", "Account", "Logged in as", "Config dir"]


def title(lines: list[str], name: str) -> str:
    [found] = [x for x in lines if x.startswith(name + " ")]
    return found


def table(lines: list[str], name: str) -> list[str]:
    """The lines of an identity's table: from its title to the blank line after it."""
    after = lines[lines.index(title(lines, name)) + 1 :]
    return after[: after.index("")] if "" in after else after


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.split("│")[1:-1]]


def row(lines: list[str], name: str, harness: str) -> list[str]:
    [found] = [
        cells(x) for x in table(lines, name) if "│" in x and cells(x)[0] == harness
    ]
    return found


def test_each_identity_has_a_table_titled_with_its_name_and_paths(home: Path) -> None:
    lines = accounts(home)
    assert "~/work" in title(lines, "work")
    personal = title(lines, "personal")
    assert "~/personal" in personal and "~/also-personal" in personal
    for name in ["work", "personal"]:
        rows = [cells(x) for x in table(lines, name) if "│" in x]
        assert rows[0] == HEADER
        assert [r[0] for r in rows[1:]] == (
            ["claude", "codex"] if name == "work" else ["claude"]
        )


def test_a_row_shows_its_accounts_with_their_billing(home: Path) -> None:
    claude = row(accounts(home), "work", "claude")
    assert claude[1] == "work-subscription (subscription), work-console (api)"


def test_a_row_shows_its_profiles_config_dir_not_the_variable_that_sets_it(
    home: Path,
) -> None:
    assert row(accounts(home), "personal", "claude")[3] == "~/.claude-personal"


def test_a_profile_without_accounts_leaves_the_cell_empty(home: Path) -> None:
    assert row(accounts(home), "work", "codex")[1] == ""


def test_logged_in_to_one_of_its_accounts_shows_who(home: Path) -> None:
    log_in(home / ".claude.json", WORK_ORG, "dan@work.example")
    assert row(accounts(home), "work", "claude")[2] == "✓ dan@work.example"


def test_logged_in_to_another_org_says_so(home: Path) -> None:
    log_in(home / ".claude.json", OTHER_ORG, "dan@elsewhere.example")
    login = row(accounts(home), "work", "claude")[2]
    assert login.startswith("✗ dan@elsewhere.example")
    assert OTHER_ORG in login


def test_not_logged_in_says_so(home: Path) -> None:
    assert row(accounts(home), "work", "claude")[2] == "○ not logged in"


def test_harnesses_that_cannot_say_who_is_logged_in_are_named_once_in_a_note(
    home: Path,
) -> None:
    lines = accounts(home)
    assert row(lines, "work", "codex")[2] == "?"
    assert lines[-1] == "? codex cannot say who it is logged in as."


def test_the_tables_columns_line_up(home: Path) -> None:
    lines = accounts(home)
    work, personal = (
        [x for x in table(lines, name) if "│" in x] for name in ["work", "personal"]
    )
    bars = {tuple(i for i, c in enumerate(x) if c == "│") for x in work + personal}
    assert len(bars) == 1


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
