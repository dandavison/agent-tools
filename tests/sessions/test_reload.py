"""`serve --reload` starts itself again when its own source changes."""

import os
from pathlib import Path

import pytest

from agent_sessions import cli, reload


def test_editing_a_source_file_is_a_change(tmp_path: Path) -> None:
    source = tmp_path / "web.py"
    source.write_text("")
    before = reload.snapshot(tmp_path)
    os.utime(source, (1, 1))
    assert reload.snapshot(tmp_path) != before


def test_an_html_template_is_watched_too(tmp_path: Path) -> None:
    page = tmp_path / "network.html"
    page.write_text("")
    before = reload.snapshot(tmp_path)
    os.utime(page, (1, 1))
    assert reload.snapshot(tmp_path) != before


def test_a_restarted_server_does_not_open_another_browser_tab() -> None:
    assert reload.argv(["agent", "sessions", "serve", "--reload"])[-1] == "--no-open"
    assert (
        reload.argv(["agent", "sessions", "serve", "--reload", "--no-open"]).count("--no-open") == 1
    )


def test_reloading_and_attending_cannot_be_combined(capsys: pytest.CaptureFixture[str]) -> None:
    """Restarting would kill an agent turn that the control channel is running."""
    assert cli.run(["serve", "--reload", "--attend", "--no-open"]) == cli.EXIT_USAGE
