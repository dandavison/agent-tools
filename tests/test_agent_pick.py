#!/usr/bin/env -S uv run --script
#
# /// script
# requires-python = ">=3.12"
# dependencies = ["pytest"]
# ///
"""Tests for agent pick."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

AGENT = Path(sys.executable).parent / "agent"

CONFIG = """
[identities.work]
paths = ["ROOT/work"]
profiles = ["claude", "codex", "agy", "pi"]

[identities.personal]
paths = ["ROOT/personal", "ROOT/also-personal"]
profiles = ["claude-personal", "codex-personal", "pi"]

[profiles.claude]
harness = "claude"
accounts = ["work-subscription", "work-console"]

[profiles.claude-personal]
harness = "claude"
accounts = ["personal-subscription"]
env = { CLAUDE_CONFIG_DIR = "~/.claude-personal" }

[profiles.codex]
harness = "codex"

[profiles.codex-personal]
harness = "codex"
env = { CODEX_HOME = "/tmp/codex-personal" }

[profiles.agy]
harness = "agy"

[profiles.pi]
harness = "pi"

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

[[models]]
name = "sonnet"
harness = "claude"
model = "claude-sonnet-5-5"
efforts = ["low", "high", "max"]
effort = "high"

[[models]]
name = "terra"
harness = "codex"
model = "gpt-6-terra"
efforts = ["low", "xhigh"]

[[models]]
name = "luna"
harness = "codex"
model = "gpt-6-luna"
openrouter = "openai/gpt-6-luna"

[[models]]
name = "neon"
harness = "agy"
model = "gemini-4-neon"
efforts = ["low", "high"]
effort = "low"

[[models]]
name = "qwen-local"
harness = "pi"
model = "mlx/qwen"
health = "http://127.0.0.1:1/v1/models"
"""


OPENROUTER_MODELS = {
    "data": [
        {
            "id": "openai/gpt-6-luna",
            "pricing": {
                "prompt": "0.0000001",
                "completion": "0.0000005",
                "input_cache_read": "0.00000001",
                "input_cache_write": "0.000000125",
            },
        }
    ]
}


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "agent-models.toml"
    path.write_text(CONFIG.replace("ROOT", str(tmp_path)))
    for d in ["work", "personal", "also-personal", "other"]:
        (tmp_path / d).mkdir()
    (tmp_path / "openrouter-models.json").write_text(json.dumps(OPENROUTER_MODELS))
    return path


def run(
    config: Path,
    *args: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(AGENT), "pick", *args],
        capture_output=True,
        check=False,
        text=True,
        cwd=cwd or config.parent / "work",
        env={
            **{k: v for k, v in os.environ.items() if k != "AGENT_MODEL"},
            "AGENT_MODELS": str(config),
            "AGENT_PRICES": str(config.parent / "openrouter-models.json"),
            "AGENT_PICK_HISTORY": str(config.parent / "pick-history.json"),
            **(env or {}),
        },
    )


def test_pick_by_name(config: Path) -> None:
    result = run(config, "luna")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "name": "luna",
        "harness": "codex",
        "model": "gpt-6-luna",
        "identity": "work",
        "profile": "codex",
        "effort": None,
        "command": ["codex", "--model", "gpt-6-luna"],
        "env": {},
        "price": {
            "input": 0.10,
            "cached_input": 0.01,
            "cache_write": 0.125,
            "output": 0.50,
        },
    }


def test_price_is_null_without_openrouter_id(config: Path) -> None:
    result = run(config, "opus")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["price"] is None


@pytest.mark.parametrize("personal", ["--personal", "-p"])
def test_personal_sets_profile_env(config: Path, personal: str) -> None:
    result = run(config, personal, "opus", cwd=config.parent / "personal")
    assert result.returncode == 0, result.stderr
    pick = json.loads(result.stdout)
    assert pick["profile"] == "claude-personal"
    assert pick["env"] == {
        "CLAUDE_CONFIG_DIR": str(Path("~/.claude-personal").expanduser())
    }


def test_each_harness_gets_its_own_profiles_env(config: Path) -> None:
    result = run(config, "-p", "luna", cwd=config.parent / "personal")
    assert result.returncode == 0, result.stderr
    pick = json.loads(result.stdout)
    assert pick["profile"] == "codex-personal"
    assert pick["env"] == {"CODEX_HOME": "/tmp/codex-personal"}


def test_identity_without_a_profile_for_the_models_harness_fails(config: Path) -> None:
    result = run(config, "-p", "neon", cwd=config.parent / "personal")
    assert result.returncode != 0
    assert "personal" in result.stderr and "agy" in result.stderr


def test_identity_with_two_profiles_for_one_harness_fails(config: Path) -> None:
    config.write_text(
        config.read_text().replace(
            'profiles = ["claude", "codex", "agy", "pi"]',
            'profiles = ["claude", "claude-personal", "codex", "agy", "pi"]',
        )
    )
    result = run(config, "opus")
    assert result.returncode != 0
    assert "claude" in result.stderr


def test_profile_with_unknown_account_fails(config: Path) -> None:
    config.write_text(
        config.read_text().replace(
            'accounts = ["personal-subscription"]', 'accounts = ["nope"]'
        )
    )
    result = run(config, "opus")
    assert result.returncode != 0
    assert "nope" in result.stderr


def test_account_with_unknown_billing_fails(config: Path) -> None:
    config.write_text(config.read_text().replace('billing = "api"', 'billing = "free"'))
    result = run(config, "opus")
    assert result.returncode != 0
    assert "free" in result.stderr


def test_list_excludes_unhealthy_local_model(config: Path) -> None:
    result = run(config, "--list")
    assert result.returncode == 0, result.stderr
    assert [line.split()[0] for line in result.stdout.splitlines()] == [
        "opus",
        "sonnet",
        "terra",
        "luna",
        "neon",
    ]


def test_unhealthy_local_model_by_name_fails(config: Path) -> None:
    result = run(config, "qwen-local")
    assert result.returncode != 0
    assert "qwen-local" in result.stderr


def test_unknown_name_fails(config: Path) -> None:
    result = run(config, "nope")
    assert result.returncode != 0
    assert "nope" in result.stderr


def test_agent_model_env_overrides_name(config: Path) -> None:
    result = run(config, "opus", env={"AGENT_MODEL": "luna"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["name"] == "luna"


def test_missing_price_cache_fails(config: Path) -> None:
    (config.parent / "openrouter-models.json").unlink()
    result = run(config, "luna")
    assert result.returncode != 0
    assert "agent prices-refresh" in result.stderr


def test_ctrl_c_in_fzf_exits_without_traceback(config: Path) -> None:
    fzf = config.parent / "fzf"
    fzf.write_text("#!/usr/bin/env bash\nkill -INT $PPID\nsleep 1\nexit 130\n")
    fzf.chmod(0o755)
    result = subprocess.run(
        [str(AGENT), "pick"],
        capture_output=True,
        check=False,
        text=True,
        cwd=config.parent / "work",
        env={
            **{k: v for k, v in os.environ.items() if k != "AGENT_MODEL"},
            "PATH": f"{config.parent}:{os.environ['PATH']}",
            "AGENT_MODELS": str(config),
            "AGENT_PRICES": str(config.parent / "openrouter-models.json"),
            "AGENT_PICK_HISTORY": str(config.parent / "pick-history.json"),
        },
    )
    assert result.returncode == 130
    assert "Traceback" not in result.stderr


WORK_ORG = "11111111-1111-1111-1111-111111111111"
PERSONAL_ORG = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def home(config: Path) -> Path:
    text = config.read_text()
    for account, org in [
        ("work-subscription", WORK_ORG),
        ("work-console", WORK_ORG),
        ("personal-subscription", PERSONAL_ORG),
    ]:
        text = text.replace(
            f"[accounts.{account}]\n", f'[accounts.{account}]\norg = "{org}"\n'
        )
    config.write_text(text)
    (config.parent / ".claude-personal").mkdir()
    return config.parent


def log_in(store: Path, org: str) -> None:
    store.write_text(json.dumps({"oauthAccount": {"organizationUuid": org}}))


@pytest.mark.parametrize(
    ("personal", "store", "org"),
    [
        ([], ".claude.json", WORK_ORG),
        (["-p", "--anywhere"], ".claude-personal/.claude.json", PERSONAL_ORG),
    ],
)
def test_claude_store_logged_in_to_its_org_is_picked(
    home: Path, personal: list[str], store: str, org: str
) -> None:
    log_in(home / store, org)
    result = run(home / "agent-models.toml", *personal, "opus", env={"HOME": str(home)})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("personal", "store", "org"),
    [
        ([], ".claude.json", PERSONAL_ORG),
        (["-p", "--anywhere"], ".claude-personal/.claude.json", WORK_ORG),
    ],
)
def test_claude_store_logged_in_to_other_org_fails(
    home: Path, personal: list[str], store: str, org: str
) -> None:
    log_in(home / store, org)
    result = run(home / "agent-models.toml", *personal, "opus", env={"HOME": str(home)})
    assert result.returncode != 0
    assert org in result.stderr
    assert "/login" in result.stderr


def test_claude_store_logged_in_to_any_of_the_profiles_accounts_is_picked(
    home: Path,
) -> None:
    text = (home / "agent-models.toml").read_text()
    other = "33333333-3333-3333-3333-333333333333"
    (home / "agent-models.toml").write_text(
        text.replace(
            f'[accounts.work-console]\norg = "{WORK_ORG}"',
            f'[accounts.work-console]\norg = "{other}"',
        )
    )
    log_in(home / ".claude.json", other)
    result = run(home / "agent-models.toml", "opus", env={"HOME": str(home)})
    assert result.returncode == 0, result.stderr


def test_claude_store_not_logged_in_is_picked(home: Path) -> None:
    result = run(home / "agent-models.toml", "opus", env={"HOME": str(home)})
    assert result.returncode == 0, result.stderr


def test_codex_ignores_claude_store_org(home: Path) -> None:
    log_in(home / ".claude.json", PERSONAL_ORG)
    result = run(home / "agent-models.toml", "luna", env={"HOME": str(home)})
    assert result.returncode == 0, result.stderr


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.mark.parametrize(
    ("dir", "identity"),
    [
        ("work", "work"),
        ("work/sub/dir", "work"),
        ("personal", "personal"),
        ("also-personal/x", "personal"),
    ],
)
def test_identity_is_chosen_by_path(config: Path, dir: str, identity: str) -> None:
    cwd = config.parent / dir
    cwd.mkdir(parents=True, exist_ok=True)
    result = run(config, "opus", cwd=cwd)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == identity


def test_worktree_identity_is_its_main_checkouts(config: Path) -> None:
    repo = config.parent / "personal" / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    worktree = config.parent / "other" / "task"
    git(repo, "worktree", "add", "-q", str(worktree))
    result = run(config, "opus", cwd=worktree)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == "personal"


def test_unmatched_path_without_identity_flag_fails(config: Path) -> None:
    result = run(config, "opus", cwd=config.parent / "other")
    assert result.returncode != 0
    assert "-p" in result.stderr and "-w" in result.stderr


def test_submodule_identity_is_its_checkouts(config: Path) -> None:
    source = config.parent / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "commit", "-q", "--allow-empty", "-m", "x")
    git(config.parent, "init", "-q")
    git(
        config.parent,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(source),
        "personal/sub",
    )
    result = run(config, "opus", cwd=config.parent / "personal" / "sub")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == "personal"


@pytest.mark.parametrize("default", ["personal", "work"])
def test_default_identity_is_used_for_unmatched_path(
    config: Path, default: str
) -> None:
    result = run(
        config, "--default-identity", default, "opus", cwd=config.parent / "other"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == default


@pytest.mark.parametrize(
    ("dir", "identity"), [("work", "work"), ("personal", "personal")]
)
def test_default_identity_does_not_override_path(
    config: Path, dir: str, identity: str
) -> None:
    default = "work" if identity == "personal" else "personal"
    result = run(config, "--default-identity", default, "opus", cwd=config.parent / dir)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == identity


@pytest.mark.parametrize(
    ("flag", "identity"),
    [
        ("-p", "personal"),
        ("--personal", "personal"),
        ("-w", "work"),
        ("--work", "work"),
    ],
)
def test_identity_flag_chooses_identity_for_unmatched_path(
    config: Path, flag: str, identity: str
) -> None:
    result = run(config, flag, "opus", cwd=config.parent / "other")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == identity


@pytest.mark.parametrize(("flag", "dir"), [("-p", "work"), ("-w", "personal")])
def test_identity_flag_contradicting_path_fails(
    config: Path, flag: str, dir: str
) -> None:
    result = run(config, flag, "opus", cwd=config.parent / dir)
    assert result.returncode != 0
    assert str(config.parent / dir) in result.stderr


@pytest.mark.parametrize(
    ("flag", "dir", "identity"),
    [("-p", "work", "personal"), ("-w", "personal", "work")],
)
def test_anywhere_lets_identity_flag_override_path(
    config: Path, flag: str, dir: str, identity: str
) -> None:
    result = run(config, flag, "--anywhere", "opus", cwd=config.parent / dir)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["identity"] == identity


def test_both_identity_flags_fail(config: Path) -> None:
    result = run(config, "-p", "-w", "opus", cwd=config.parent / "other")
    assert result.returncode != 0


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("sonnet", ["claude", "--model", "claude-sonnet-5-5", "--effort", "low"]),
        (
            "terra",
            ["codex", "--model", "gpt-6-terra", "-c", "model_reasoning_effort=low"],
        ),
        # agy rejects --effort for some models, and takes the effort as part of the id.
        ("neon", ["agy", "--model", "gemini-4-neon-low"]),
    ],
)
def test_effort_goes_into_command(config: Path, name: str, command: list[str]) -> None:
    result = run(config, "-e", "low", name)
    assert result.returncode == 0, result.stderr
    pick = json.loads(result.stdout)
    assert (pick["effort"], pick["command"]) == ("low", command)


def test_effort_not_offered_by_model_fails(config: Path) -> None:
    result = run(config, "-e", "xhigh", "sonnet")
    assert result.returncode != 0
    assert "xhigh" in result.stderr


def test_effort_for_model_without_efforts_fails(config: Path) -> None:
    result = run(config, "-e", "low", "opus")
    assert result.returncode != 0


def test_agent_effort_env_overrides_e(config: Path) -> None:
    result = run(config, "-e", "low", "sonnet", env={"AGENT_EFFORT": "max"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["effort"] == "max"


def fake_fzf(config: Path, script: str) -> dict[str, str]:
    fzf = config.parent / "fzf"
    fzf.write_text(f"#!/usr/bin/env bash\n{script}\n")
    fzf.chmod(0o755)
    return {"PATH": f"{config.parent}:{os.environ['PATH']}"}


def test_effort_is_chosen_with_fzf_after_model(config: Path) -> None:
    env = fake_fzf(
        config,
        f'cat > "{config.parent}/fzf.stdin"; printf "%s\\n" "$@" > "{config.parent}/fzf.argv"; echo max',
    )
    result = run(config, "sonnet", env=env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["effort"] == "max"
    assert (config.parent / "fzf.stdin").read_text().split() == ["low", "high", "max"]
    # The cursor starts on the model's default effort, the second row.
    assert "load:pos(2)" in (config.parent / "fzf.argv").read_text().splitlines()


def test_model_without_efforts_is_not_asked_for_one(config: Path) -> None:
    env = fake_fzf(config, "exit 1")
    result = run(config, "opus", env=env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["command"] == [
        "claude",
        "--model",
        "claude-opus-5-5",
    ]


def test_no_fzf_uses_models_default_effort(config: Path) -> None:
    result = run(config, "--no-fzf", "sonnet")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["effort"] == "high"


def test_no_fzf_without_default_effort_fails(config: Path) -> None:
    result = run(config, "--no-fzf", "terra")
    assert result.returncode != 0
    assert "AGENT_EFFORT" in result.stderr


def test_default_effort_not_in_efforts_fails(config: Path) -> None:
    config.write_text(
        config.read_text().replace('effort = "high"', 'effort = "medium"')
    )
    result = run(config, "-e", "low", "sonnet")
    assert result.returncode != 0
    assert "medium" in result.stderr


def pick_via_fzf(
    config: Path, choice: str, *args: str, cwd: Path | None = None
) -> list[str]:
    stdin = config.parent / "fzf.stdin"
    env = fake_fzf(config, f'cat > "{stdin}"; echo {choice}')
    result = run(config, *args, env=env, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return [line.split()[0] for line in stdin.read_text().splitlines()]


def test_picker_offers_models_in_most_recently_used_order(config: Path) -> None:
    assert run(config, "luna").returncode == 0
    assert run(config, "-e", "low", "neon").returncode == 0

    offered = pick_via_fzf(config, "opus")
    assert offered == ["neon", "luna", "opus", "sonnet", "terra"]

    offered_again = pick_via_fzf(config, "luna")
    assert offered_again == ["opus", "neon", "luna", "sonnet", "terra"]


def test_picker_recency_is_separate_for_work_and_personal(config: Path) -> None:
    assert run(config, "luna", cwd=config.parent / "work").returncode == 0
    assert (
        run(config, "-e", "high", "sonnet", cwd=config.parent / "personal").returncode
        == 0
    )

    work_order = pick_via_fzf(config, "opus", cwd=config.parent / "work")
    assert work_order == ["luna", "opus", "sonnet", "terra", "neon"]

    personal_order = pick_via_fzf(config, "opus", cwd=config.parent / "personal")
    assert personal_order == ["sonnet", "opus", "terra", "luna", "neon"]


def test_failed_pick_does_not_update_recency(config: Path) -> None:
    assert (
        run(config, "-e", "low", "neon", cwd=config.parent / "personal").returncode != 0
    )

    personal_order = pick_via_fzf(config, "opus", cwd=config.parent / "personal")
    assert personal_order == ["opus", "sonnet", "terra", "luna", "neon"]
