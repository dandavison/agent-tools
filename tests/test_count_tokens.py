"""Tests for agent count-tokens, against a fake Anthropic API that counts characters."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    # At run time `conftest` is tests/sessions/conftest.py, which is on the path.
    from conftest import FakeAnthropic

AGENT = Path(sys.executable).parent / "agent"


def count_tokens(
    *args: str, input: str = "", cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(AGENT), "count-tokens", *args],
        input=input,
        capture_output=True,
        check=False,
        text=True,
        cwd=cwd,
    )


def test_stdin_is_counted_by_the_api_as_one_user_message(
    anthropic_api: FakeAnthropic,
) -> None:
    result = count_tokens(input="one two three")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "13\n"
    assert result.stderr == ""
    [request] = anthropic_api.requests
    assert request["path"] == "/v1/messages/count_tokens"
    assert request["api_key"] == "test-key"
    assert request["model"] == "claude-opus-5-5"
    assert request["messages"] == [{"role": "user", "content": "one two three"}]


def test_files_are_counted_together_as_one_user_message(
    anthropic_api: FakeAnthropic, tmp_path: Path
) -> None:
    (tmp_path / "a.md").write_text("alpha\n")
    (tmp_path / "b.md").write_text("bravo\n")
    result = count_tokens("a.md", "b.md", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "12\n"
    [request] = anthropic_api.requests
    assert request["messages"] == [{"role": "user", "content": "alpha\nbravo\n"}]


@pytest.mark.parametrize("option", ["-m", "--model"])
def test_model_option_chooses_the_model(
    anthropic_api: FakeAnthropic, option: str
) -> None:
    result = count_tokens(option, "claude-sonnet-5-5", input="hello")
    assert result.returncode == 0, result.stderr
    [request] = anthropic_api.requests
    assert request["model"] == "claude-sonnet-5-5"


def test_without_credentials_tokens_are_estimated_and_stderr_says_so(
    anthropic_api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    result = count_tokens(input="x" * 27)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "10\n"
    assert "estimated as characters / 2.6" in result.stderr
    assert "no Anthropic credentials" in result.stderr
    assert anthropic_api.requests == []


@pytest.mark.parametrize("status", [400, 401, 413, 500, 529])
def test_an_api_error_fails_without_estimating(
    anthropic_api: FakeAnthropic, status: int
) -> None:
    anthropic_api.status = status
    result = count_tokens(input="hello")
    assert result.returncode != 0
    assert result.stdout == ""
    assert f"fake failure {status}" in result.stderr
    assert "estimated" not in result.stderr


def test_an_unreachable_api_fails_without_estimating(
    anthropic_api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{port}")
    result = count_tokens(input="hello")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "connection" in result.stderr.lower()
    assert "estimated" not in result.stderr
