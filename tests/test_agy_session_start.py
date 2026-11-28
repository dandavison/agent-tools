"""Tests for agent agy-session-start: Antigravity SessionStart hook that injects an
identity's instructions based on the repo's main checkout."""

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
profiles = ["agy"]
instructions = ["~/work-instructions.md"]

[identities.personal]
paths = ["ROOT/personal"]
profiles = ["agy"]

[profiles.agy]
harness = "agy"

[[models]]
name = "neon"
harness = "agy"
model = "gemini-4-neon"
"""


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init")
    (path / "README.md").write_text("hi\n")
    git(path, "add", "README.md")
    git(path, "commit", "-m", "init")
    return path


@pytest.fixture
def env_home(tmp_path: Path) -> Path:
    (tmp_path / "agent-models.toml").write_text(CONFIG.replace("ROOT", str(tmp_path)))
    (tmp_path / "work-instructions.md").write_text("Work rules.\n")
    return tmp_path


def run_hook(
    home: Path, payload: dict[str, object]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(AGENT), "agy-session-start"],
        input=json.dumps(payload),
        capture_output=True,
        check=False,
        text=True,
        env={
            **os.environ,
            "AGENT_MODELS": str(home / "agent-models.toml"),
            "HOME": str(home),
        },
    )


def test_injects_identity_instructions_for_repo_in_identity_paths(
    env_home: Path,
) -> None:
    repo = init_repo(env_home / "work" / "repo")
    result = run_hook(env_home, {"cwd": str(repo)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "Work rules.\n"}}]
    }


def test_injects_instructions_for_worktree_outside_identity_paths(
    env_home: Path,
) -> None:
    repo = init_repo(env_home / "work" / "repo")
    worktree = env_home / "elsewhere" / "wt"
    git(repo, "worktree", "add", "-b", "feature", str(worktree))
    result = run_hook(env_home, {"cwd": str(worktree)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "Work rules.\n"}}]
    }


def test_uses_workspace_paths_when_cwd_absent(env_home: Path) -> None:
    repo = init_repo(env_home / "work" / "repo")
    result = run_hook(env_home, {"workspacePaths": [str(repo)]})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "Work rules.\n"}}]
    }


def test_returns_empty_object_outside_identity_paths(env_home: Path) -> None:
    other = env_home / "other"
    other.mkdir()
    result = run_hook(env_home, {"cwd": str(other)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_returns_empty_object_when_identity_has_no_instructions(
    env_home: Path,
) -> None:
    repo = init_repo(env_home / "personal" / "repo")
    result = run_hook(env_home, {"cwd": str(repo)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_fails_when_instruction_file_is_missing(env_home: Path) -> None:
    (env_home / "work-instructions.md").unlink()
    repo = init_repo(env_home / "work" / "repo")
    result = run_hook(env_home, {"cwd": str(repo)})
    assert result.returncode != 0
    assert "work-instructions.md" in result.stderr


def test_fails_when_stdin_has_no_directory(env_home: Path) -> None:
    result = run_hook(env_home, {})
    assert result.returncode != 0
    assert "cwd" in result.stderr or "workspacePaths" in result.stderr


def test_splits_large_instruction_file_into_multiple_steps(env_home: Path) -> None:
    lines = [f"line {i:04d} " + ("x" * 90) + "\n" for i in range(600)]
    text = "".join(lines)
    assert len(text.encode()) > 50_000
    (env_home / "work-instructions.md").write_text(text)
    repo = init_repo(env_home / "work" / "repo")
    result = run_hook(env_home, {"cwd": str(repo)})
    assert result.returncode == 0, result.stderr
    steps = json.loads(result.stdout)["injectSteps"]
    assert len(steps) >= 2
    chunks = [step["systemMessage"]["systemMessage"] for step in steps]
    assert all(len(c.encode()) <= 40_000 for c in chunks)
    assert "".join(chunks) == text
