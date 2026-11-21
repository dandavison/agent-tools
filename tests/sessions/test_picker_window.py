"""The latest picker lives in a tmux window of its own, so leaving it keeps it as it was."""

import os
import shutil
import subprocess
import time
from collections.abc import Iterator

import pytest

from agent_sessions import picker

pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")


def tmux(socket: str, *args: str) -> str:
    return subprocess.run(
        ["tmux", "-L", socket, *args], capture_output=True, text=True, check=False, timeout=10
    ).stdout.strip()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A tmux server of its own, with one window to start from, as the one tmux client sees it."""
    socket = f"picker-window-{os.getpid()}"
    tmux(socket, "new-session", "-d", "-s", "0", "-n", "home", "sleep 300")
    monkeypatch.setenv("AGENT_SESSIONS_TMUX_SOCKET", socket)
    yield socket
    tmux(socket, "kill-server")


def current(socket: str) -> str:
    return tmux(socket, "display-message", "-p", "-t", "0", "#{window_name}")


def pane_pid(socket: str) -> str:
    return tmux(socket, "display-message", "-p", "-t", "0", "#{pane_pid}")


def test_the_first_time_it_opens_a_window_running_the_picker(server: str) -> None:
    picker.window(command="sleep 300")
    assert current(server) == picker.WINDOW


def test_from_the_picker_it_goes_back_where_it_came_from(server: str) -> None:
    picker.window(command="sleep 300")
    picker.window(command="sleep 300")
    assert current(server) == "home"


def test_coming_back_finds_the_same_picker_still_running(server: str) -> None:
    picker.window(command="sleep 300")
    running = pane_pid(server)
    picker.window(command="sleep 300")
    picker.window(command="sleep 300")
    assert current(server) == picker.WINDOW
    assert pane_pid(server) == running


def test_a_picker_that_has_exited_is_opened_again(server: str) -> None:
    picker.window(command="true")
    time.sleep(0.5)
    assert current(server) == "home"
    picker.window(command="sleep 300")
    assert current(server) == picker.WINDOW


def test_showing_it_from_the_picker_stays_there(server: str) -> None:
    """From another app the picker is wanted, whichever window tmux happens to be in."""
    picker.window(command="sleep 300")
    picker.window(command="sleep 300", toggle=False)
    assert current(server) == picker.WINDOW
