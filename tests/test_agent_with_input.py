#!/usr/bin/env -S uv run --script
#
# /// script
# requires-python = ">=3.12"
# dependencies = ["pytest"]
# ///
"""Tests for agent-with-input, using fake tmux, claude and codex executables."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
SCRIPT_PATH = REPO / "src" / "agent_tools" / "libexec" / "agent-with-input"

CONFIG = """
[identities.work]
paths = ["ROOT/work"]
profiles = ["claude", "codex"]

[identities.personal]
paths = ["ROOT/personal"]
profiles = ["claude-personal", "codex"]

[profiles.claude]
harness = "claude"

[profiles.claude-personal]
harness = "claude"
env = { CLAUDE_CONFIG_DIR = "/tmp/claude-personal" }

[profiles.codex]
harness = "codex"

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
"""

FAKE_TMUX = """\
printf '%s\\n' "$*" >> "$TMUX_LOG"
case "$1" in
    load-buffer) cat > /dev/null ;;
    display-message) echo /dev/null ;;
    capture-pane) echo "Claude Code" ;;
esac
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "agent-models.toml").write_text(CONFIG.replace("ROOT", str(tmp_path)))
    (tmp_path / "work").mkdir()
    (tmp_path / "personal").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "tmux").write_text(f"#!/usr/bin/env bash\n{FAKE_TMUX}")
    (bin_dir / "tmux").chmod(0o755)
    for cli in ["claude", "codex"]:
        (bin_dir / cli).write_text(
            "#!/usr/bin/env bash\n"
            f'printf "%s\\n" "$@" > "{bin_dir}/{cli}.argv"\n'
            f'echo "${{CLAUDE_CONFIG_DIR:-}}" > "{bin_dir}/{cli}.env"\n'
        )
        (bin_dir / cli).chmod(0o755)
    return tmp_path


def run(
    home: Path, *args: str, env: dict[str, str] | None = None, cwd: str = "work"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT_PATH), *args],
        capture_output=True,
        check=False,
        text=True,
        cwd=home / cwd,
        input="the input",
        env={
            **{k: v for k, v in os.environ.items() if k != "AGENT_MODEL"},
            "PATH": f"{home / 'bin'}:{os.environ['PATH']}",
            "AGENT_MODELS": str(home / "agent-models.toml"),
            "AGENT_PICK_HISTORY": str(home / "pick-history.json"),
            "TMUX": "fake",
            "TMUX_PANE": "%0",
            "TMUX_LOG": str(home / "bin" / "tmux.log"),
            **(env or {}),
        },
    )


def argv(home: Path, cli: str) -> list[str]:
    return (home / "bin" / f"{cli}.argv").read_text().splitlines()


def test_m_starts_picked_cli_with_model(home: Path) -> None:
    result = run(home, "-m", "luna")
    assert result.returncode == 0, result.stderr
    assert argv(home, "codex") == ["--model", "gpt-6-luna"]


@pytest.mark.parametrize("personal", ["--personal", "-p"])
def test_personal_sets_account_env(home: Path, personal: str) -> None:
    result = run(home, personal, "-m", "opus", cwd="personal")
    assert result.returncode == 0, result.stderr
    assert argv(home, "claude") == ["--model", "claude-opus-5-5"]
    assert (home / "bin" / "claude.env").read_text().strip() == "/tmp/claude-personal"


def test_name_names_the_claude_session(home: Path) -> None:
    result = run(home, "-m", "opus", "--name", "meeting-prep")
    assert result.returncode == 0, result.stderr
    assert argv(home, "claude") == [
        "--model",
        "claude-opus-5-5",
        "--name",
        "meeting-prep",
    ]


def test_agent_model_env_overrides_m(home: Path) -> None:
    result = run(home, "-m", "opus", env={"AGENT_MODEL": "luna"})
    assert result.returncode == 0, result.stderr
    assert argv(home, "codex") == ["--model", "gpt-6-luna"]


def test_explicit_agent_is_not_picked(home: Path) -> None:
    result = run(home, "--", "codex", "x")
    assert result.returncode == 0, result.stderr
    assert argv(home, "codex") == ["x"]


def test_failed_pick_starts_nothing(home: Path) -> None:
    result = run(home, "-m", "nonexistent")
    assert result.returncode != 0
    assert not (home / "bin" / "claude.argv").exists()


def test_effort_goes_to_cli(home: Path) -> None:
    result = run(home, "-m", "sonnet", "-e", "max")
    assert result.returncode == 0, result.stderr
    assert argv(home, "claude") == ["--model", "claude-sonnet-5-5", "--effort", "max"]


def test_disables_pane_input_until_paste(home: Path) -> None:
    result = run(home, "-m", "opus")
    assert result.returncode == 0, result.stderr
    calls = (home / "bin" / "tmux.log").read_text().splitlines()
    disable_idx = calls.index("select-pane -t %0 -d")
    capture_idx = next(i for i, c in enumerate(calls) if c.startswith("capture-pane "))
    enable_idx = calls.index("select-pane -t %0 -e")
    paste_idx = next(i for i, c in enumerate(calls) if c.startswith("paste-buffer "))
    assert disable_idx < capture_idx < enable_idx < paste_idx


def test_shows_spinner_while_waiting_to_paste(home: Path) -> None:
    result = run(home, "-m", "opus")
    assert result.returncode == 0, result.stderr
    calls = (home / "bin" / "tmux.log").read_text().splitlines()
    spinner_msgs = [c for c in calls if "Waiting to paste input..." in c]
    assert len(spinner_msgs) >= 2
    assert len(set(spinner_msgs)) >= 2
    assert calls[-1].startswith("display-message -t %0 -C -N -d 1")
