"""Tests for agent count-tokens."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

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


def test_stdin_is_estimated_as_characters_over_2_6() -> None:
    result = count_tokens(input="x" * 52)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "20\n"


def test_files_are_counted_together(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x" * 13)
    (tmp_path / "b.md").write_text("y" * 13)
    result = count_tokens("a.md", "b.md", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "10\n"


def test_a_missing_file_fails(tmp_path: Path) -> None:
    result = count_tokens("nope.md", cwd=tmp_path)
    assert result.returncode != 0
    assert result.stdout == ""
