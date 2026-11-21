"""The latest picker lives in a tmux window of its own, so leaving it keeps it as it was.

`agent sessions-window` switches to that window. It is plain tmux, so that the
key it is bound to acts at once.
"""

import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "src" / "agent_tools" / "libexec" / "agent-sessions-window"
WINDOW = "sessions"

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


def window(server: str, mode: str = "toggle", command: str = "sleep 300") -> None:
    subprocess.run(
        [str(SCRIPT), mode],
        check=True,
        timeout=10,
        env=os.environ | {"AGENT_SESSIONS_TMUX_SOCKET": server, "AGENT_SESSIONS_PICKER": command},
    )


def current(socket: str) -> str:
    return tmux(socket, "display-message", "-p", "-t", "0", "#{window_name}")


def pane_pid(socket: str) -> str:
    return tmux(socket, "display-message", "-p", "-t", "0", "#{pane_pid}")


def test_the_first_time_it_opens_a_window_running_the_picker(server: str) -> None:
    window(server)
    assert current(server) == WINDOW


def test_from_the_picker_it_goes_back_where_it_came_from(server: str) -> None:
    window(server)
    window(server)
    assert current(server) == "home"


def test_coming_back_finds_the_same_picker_still_running(server: str) -> None:
    window(server)
    running = pane_pid(server)
    window(server)
    window(server)
    assert current(server) == WINDOW
    assert pane_pid(server) == running


def test_a_picker_that_has_exited_is_opened_again(server: str) -> None:
    window(server, command="true")
    time.sleep(0.5)
    assert current(server) == "home"
    window(server)
    assert current(server) == WINDOW


def test_showing_it_from_the_picker_stays_there(server: str) -> None:
    """From another app the picker is wanted, whichever window tmux happens to be in."""
    window(server)
    window(server, "show")
    assert current(server) == WINDOW
