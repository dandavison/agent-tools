#!/usr/bin/env -S uv run --script
#
# /// script
# requires-python = ">=3.12"
# dependencies = ["pytest"]
# ///
"""Tests for agent run, using fake claude, codex and agy executables."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
AGENT = Path(sys.executable).parent / "agent"
LIBEXEC = REPO / "src" / "agent_tools" / "libexec"

CONFIG = """
[identities.work]
paths = ["ROOT/work"]
profiles = ["claude", "codex", "agy"]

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

[profiles.agy]
harness = "agy"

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
openrouter = "google/gemini-4-neon"
efforts = ["low", "high"]
effort = "low"

[[models]]
name = "hydrogen"
harness = "agy"
model = "gemini-4-hydrogen"
"""

OPENROUTER_MODELS = {
    "data": [
        {
            "id": "openai/gpt-6-luna",
            "pricing": {
                "prompt": "0.000001",
                "completion": "0.000002",
                "input_cache_read": "0",
                "input_cache_write": "0",
            },
        },
        {
            "id": "google/gemini-4-neon",
            "pricing": {
                "prompt": "0.000003",
                "completion": "0.000015",
                "input_cache_read": "0.0000003",
                "input_cache_write": "0",
            },
        },
    ]
}

CLAUDE_EVENTS = [
    {
        "type": "assistant",
        "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]},
    },
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "answer"}]}},
    {"type": "result", "subtype": "success", "num_turns": 2, "total_cost_usd": 0.0123},
]

CODEX_EVENTS = [
    {"type": "item.started", "item": {"type": "command_execution"}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
    {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 1000,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "output_tokens": 500,
        },
    },
]


AGY_EVENTS = [
    {"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon"}},
    {
        "event": "step_update",
        "step_update": {"step_index": 0, "state": "DONE", "step_type": "user_input"},
    },
    {
        "event": "step_update",
        "step_update": {
            "step_index": 1,
            "state": "ACTIVE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": {"CommandLine": "ls"}},
        },
    },
    {
        "event": "step_update",
        "step_update": {
            "step_index": 1,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "run_command",
            "tool_info": {
                "name": "run_command",
                "parameters": {"CommandLine": "ls"},
                "output": "a.txt",
            },
        },
    },
    {
        "event": "step_update",
        "step_update": {
            "step_index": 2,
            "state": "ACTIVE",
            "step_type": "agent_response",
            "text_delta": "the ",
        },
    },
    {
        "event": "step_update",
        "step_update": {
            "step_index": 2,
            "state": "DONE",
            "step_type": "agent_response",
            "text_delta": "answer",
        },
    },
    {
        "event": "result",
        "result": {
            "conversation_id": "c1",
            "status": "SUCCESS",
            "response": "the answer",
            "num_turns": 1,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 400,
                "thinking_tokens": 100,
                "cache_read_tokens": 10000,
                "total_tokens": 1500,
            },
        },
    },
]

AGY_FAILURE = [
    {
        "event": "result",
        "result": {
            "conversation_id": "",
            "status": "ERROR",
            "response": "",
            "error": "model gemini-4-neon is not recognized",
            "num_turns": 0,
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "cache_read_tokens": 0,
                "total_tokens": 0,
            },
        },
    },
]


def fake_cli(path: Path, events: list[dict]) -> None:
    """Record argv and the CLAUDE_CONFIG_DIR env var, then emit canned events."""
    lines = "\n".join(json.dumps(e) for e in events)
    path.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" > "{path}.argv"\n'
        f'echo "${{CLAUDE_CONFIG_DIR:-}}" > "{path}.env"\n'
        f"cat <<'EOF'\n{lines}\nEOF\n"
    )
    path.chmod(0o755)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "agent-models.toml").write_text(CONFIG.replace("ROOT", str(tmp_path)))
    (tmp_path / "work").mkdir()
    (tmp_path / "personal").mkdir()
    (tmp_path / "openrouter-models.json").write_text(json.dumps(OPENROUTER_MODELS))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_cli(bin_dir / "claude", CLAUDE_EVENTS)
    fake_cli(bin_dir / "codex", CODEX_EVENTS)
    fake_cli(bin_dir / "agy", AGY_EVENTS)
    return tmp_path


def run(
    home: Path,
    *args: str,
    stdin: str = "",
    env: dict[str, str] | None = None,
    cwd: str = "work",
) -> subprocess.CompletedProcess[str]:
    base_env = {k: v for k, v in os.environ.items() if k != "AGENT_MODEL"}
    return subprocess.run(
        [str(AGENT), "run", *args],
        input=stdin,
        capture_output=True,
        check=False,
        text=True,
        cwd=home / cwd,
        env={
            **base_env,
            "PATH": f"{home / 'bin'}:{os.environ['PATH']}",
            "AGENT_MODELS": str(home / "agent-models.toml"),
            "AGENT_PRICES": str(home / "openrouter-models.json"),
            "AGENT_PICK_HISTORY": str(home / "pick-history.json"),
            **(env or {}),
        },
    )


def prompt_sent_to(home: Path, cli: str) -> str:
    return (home / "bin" / f"{cli}.argv").read_text().splitlines()[-1]


@pytest.fixture
def script(home: Path) -> Path:
    path = home / "standup"
    path.write_text("#!/usr/bin/env -S agent run -m opus\nSummarise.\n")
    return path


def test_stdin_prompt_answer_on_stdout_progress_on_stderr(home: Path) -> None:
    result = run(home, "-m", "opus", stdin="hello")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "answer\n"
    assert "Bash" in result.stderr
    assert "$0.0123" in result.stderr
    assert prompt_sent_to(home, "claude") == "hello"


def test_script_file_strips_shebang_and_appends_args_and_stdin(
    home: Path, script: Path
) -> None:
    result = run(home, "-m", "opus", str(script), "a1", "a2", stdin="data")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / "claude.argv").read_text()
    assert "#!" not in argv
    assert "Summarise." in argv
    assert "a1 a2" in argv
    assert "data" in argv


def test_agent_model_env_overrides_m(home: Path, script: Path) -> None:
    result = run(home, "-m", "opus", str(script), env={"AGENT_MODEL": "luna"})
    assert result.returncode == 0, result.stderr
    assert (home / "bin" / "codex.argv").exists()
    assert not (home / "bin" / "claude.argv").exists()


def test_no_model_without_terminal_fails(home: Path) -> None:
    result = run(home, stdin="hello")
    assert result.returncode != 0
    assert "AGENT_MODEL" in result.stderr


def test_tool_call_detail_truncated_to_columns(home: Path) -> None:
    events = [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": "ls " + "x" * 100},
                    },
                    {
                        "type": "tool_use",
                        "name": "Read",
                        "input": {"file_path": "/a/b.py"},
                    },
                    {
                        "type": "tool_use",
                        "name": "Read",
                        "input": {"file_path": "/c/d.py"},
                    },
                ]
            },
        },
        CLAUDE_EVENTS[-1],
    ]
    fake_cli(home / "bin" / "claude", events)
    result = run(home, "-m", "opus", stdin="hello", env={"COLUMNS": "40"})
    lines = result.stderr.splitlines()
    assert lines[0].startswith("[tool: Bash] ls xxx")
    assert lines[1] == "[tool: Read] /a/b.py"
    assert lines[2] == "[tool: Read] /c/d.py"
    assert all(len(line) <= 40 for line in lines[:3])


def test_codex_answer_on_stdout_cost_on_stderr(home: Path) -> None:
    result = run(home, "-m", "luna", stdin="hello")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "answer\n"
    assert "command_execution" in result.stderr
    assert "$0.002" in result.stderr


def test_agy_answer_on_stdout_tool_calls_and_cost_on_stderr(home: Path) -> None:
    result = run(home, "-m", "neon", stdin="hello")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "the answer\n"
    lines = result.stderr.splitlines()
    assert lines[0] == "[tool: run_command] ls"
    # 1000 input at $3, 10000 cached at $0.30, 500 output and thinking at $15, per million.
    assert lines[-1] == "--- done: $0.0135 ---"


def test_agy_prompt_is_the_value_of_print(home: Path) -> None:
    result = run(home, "-m", "neon", stdin="hello")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / "agy.argv").read_text().splitlines()
    assert argv[:2] == ["--model", "gemini-4-neon-low"]
    assert "--effort" not in argv
    assert argv[-2:] == ["--print", "hello"]
    assert argv[argv.index("--output-format") + 1] == "stream-json"


def test_agy_without_price_counts_tokens(home: Path) -> None:
    result = run(home, "-m", "hydrogen", stdin="hello")
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines()[-1] == "--- done: 11500 tokens ---"


def test_agy_failure_is_reported(home: Path) -> None:
    fake_cli(home / "bin" / "agy", AGY_FAILURE)
    result = run(home, "-m", "neon", stdin="hello")
    assert "not recognized" in result.stderr


def test_no_tools_agy_fails(home: Path) -> None:
    result = run(home, "--no-tools", "-m", "neon", stdin="hello")
    assert result.returncode != 0
    assert "agy" in result.stderr
    assert not (home / "bin" / "agy.argv").exists()


def test_model_whose_harness_the_identity_has_no_profile_for_fails(home: Path) -> None:
    result = run(home, "-m", "neon", stdin="hello", cwd="personal")
    assert result.returncode != 0
    assert "agy" in result.stderr
    assert not (home / "bin" / "agy.argv").exists()


@pytest.mark.parametrize("personal", ["--personal", "-p"])
def test_personal_sets_profile_env(home: Path, personal: str) -> None:
    result = run(home, personal, "-m", "opus", stdin="hello", cwd="personal")
    assert result.returncode == 0, result.stderr
    assert (home / "bin" / "claude.env").read_text().strip() == "/tmp/claude-personal"


def test_no_tools_claude(home: Path) -> None:
    result = run(home, "--no-tools", "-m", "opus", stdin="hello")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / "claude.argv").read_text().splitlines()
    assert argv[argv.index("--tools") + 1] == ""


def test_no_tools_codex_is_read_only(home: Path) -> None:
    result = run(home, "--no-tools", "-m", "luna", stdin="hello")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / "codex.argv").read_text().splitlines()
    assert argv[argv.index("--sandbox") + 1] == "read-only"


def test_ctrl_c_exits_without_traceback(home: Path) -> None:
    claude = home / "bin" / "claude"
    claude.write_text("#!/usr/bin/env bash\nkill -INT $PPID\nsleep 1\n")
    result = run(home, "-m", "opus", stdin="hello")
    assert result.returncode == 130
    assert "Traceback" not in result.stderr


def test_identity_flag_overrides_path(home: Path) -> None:
    result = run(home, "-p", "-m", "opus", stdin="hello", cwd="work")
    assert result.returncode == 0, result.stderr
    assert (home / "bin" / "claude.env").read_text().strip() == "/tmp/claude-personal"


def test_unmatched_path_without_identity_flag_fails(home: Path) -> None:
    (home / "other").mkdir()
    result = run(home, "-m", "opus", stdin="hello", cwd="other")
    assert result.returncode != 0


def test_default_identity_is_used_for_unmatched_path(home: Path) -> None:
    (home / "other").mkdir()
    result = run(
        home, "--default-identity", "personal", "-m", "opus", stdin="hello", cwd="other"
    )
    assert result.returncode == 0, result.stderr
    assert (home / "bin" / "claude.env").read_text().strip() == "/tmp/claude-personal"


def test_default_identity_does_not_override_path(home: Path) -> None:
    result = run(
        home, "--default-identity", "personal", "-m", "opus", stdin="hello", cwd="work"
    )
    assert result.returncode == 0, result.stderr
    assert (home / "bin" / "claude.env").read_text().strip() != "/tmp/claude-personal"


@pytest.mark.parametrize("script", ["suggest-command", "exfiltrate", "prepare-session"])
def test_prompt_script_declares_its_identity(script: str) -> None:
    shebang = (LIBEXEC / f"agent-{script}").read_text().splitlines()[0]
    assert shebang.startswith("#!/usr/bin/env -S agent run ")
    assert {"-w", "-p"} & set(shebang.split())


@pytest.mark.parametrize(
    ("name", "cli", "args"),
    [
        ("sonnet", "claude", ["--effort", "low"]),
        ("terra", "codex", ["-c", "model_reasoning_effort=low"]),
        ("neon", "agy", ["--model", "gemini-4-neon-low"]),
    ],
)
def test_effort_goes_to_cli(home: Path, name: str, cli: str, args: list[str]) -> None:
    result = run(home, "-m", name, "-e", "low", stdin="hello")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / f"{cli}.argv").read_text().splitlines()
    i = argv.index(args[0])
    assert argv[i : i + len(args)] == args


def test_no_effort_without_terminal_uses_models_default(home: Path) -> None:
    result = run(home, "-m", "sonnet", stdin="hello")
    assert result.returncode == 0, result.stderr
    argv = (home / "bin" / "claude.argv").read_text().splitlines()
    assert argv[argv.index("--effort") + 1] == "high"


def test_no_effort_without_terminal_or_default_fails(home: Path) -> None:
    result = run(home, "-m", "terra", stdin="hello")
    assert result.returncode != 0
    assert "AGENT_EFFORT" in result.stderr


# suggest-command gets its model and effort from the Ctrl-X Ctrl-A widget (tests/test-agent-text).
@pytest.mark.parametrize("script", ["exfiltrate", "prepare-session"])
def test_prompt_script_declares_its_effort(script: str) -> None:
    shebang = (LIBEXEC / f"agent-{script}").read_text().splitlines()[0]
    assert "-e" in shebang.split()
