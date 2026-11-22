"""SKILL.md's CLI reference is generated, so it must match the CLI."""

from pathlib import Path

from agent_tools.skill import MARKER, reference

SKILL = Path(__file__).parent.parent / "SKILL.md"


def test_skill_ends_with_the_current_cli_reference() -> None:
    text = SKILL.read_text()
    assert MARKER in text, "run `make skill`"
    assert text.split(MARKER, 1)[1] == reference(), "run `make skill`"


def test_reference_has_every_agent_and_agent_sessions_command() -> None:
    text = reference()
    for command in [
        "run",
        "context",
        "new",
        "quiz",
        "overview",
        "prepare-session",
        "sessions",
    ]:
        assert f"\n  {command}\n" in text, command
    for command in ["search", "show", "context", "cat", "tree", "resume", "serve"]:
        assert f"### `agent sessions {command}" in text, command


def test_reference_leaves_out_the_control_channel() -> None:
    text = reference()
    for command in ["issue", "attend"]:
        assert f"### `agent sessions {command}" not in text, command
    assert "--attend" not in text


def test_sending_a_message_into_a_session_is_not_offered_to_agents() -> None:
    assert "agent sessions send" not in reference()
