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


def accounts(home: Path) -> list[str]:
    result = subprocess.run(
        [str(AGENT), "accounts"],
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
    assert str(home / "work") in work
    assert (
        str(home / "personal") in personal and str(home / "also-personal") in personal
    )
    assert lines.index(work) < lines.index(line(lines, "codex")) < lines.index(personal)


def test_a_profile_shows_its_harness_its_settings_and_its_accounts_with_their_billing(
    home: Path,
) -> None:
    lines = accounts(home)
    claude = line(lines, "claude")
    assert (
        "work-subscription (subscription)" in claude and "work-console (api)" in claude
    )
    personal = line(lines, "claude-personal")
    assert f"CLAUDE_CONFIG_DIR={Path('~/.claude-personal').expanduser()}" in personal
    assert "personal-subscription (subscription)" in personal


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
