"""The latest picker lives in a tmux window of its own, so leaving it keeps it as it was.

`agent sessions-window` switches to that window. It is plain tmux, so that the
key it is bound to acts at once.
"""

import os
import shutil
import socketserver
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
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


SOCKET = Path(f"/tmp/picker-window-test-{os.getpid()}.sock")


def window(server: str, mode: str = "toggle", command: str = "sleep 300") -> None:
    subprocess.run(
        [str(SCRIPT), mode],
        check=True,
        timeout=10,
        env=os.environ
        | {
            "AGENT_SESSIONS_TMUX_SOCKET": server,
            "AGENT_SESSIONS_PICKER": command,
            "AGENT_SESSIONS_PICKER_SOCKET": str(SOCKET),
        },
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


def test_a_new_picker_listens_on_the_known_socket(server: str, tmp_path: Path) -> None:
    told = tmp_path / "listening-on"
    window(server, command=f"sh -c 'echo $FZFUI_LISTEN > {told}; sleep 300'")
    time.sleep(0.5)
    assert told.read_text().strip() == str(SOCKET)


@pytest.fixture
def fzf() -> Iterator[list[str]]:
    """A stand-in for the picker's fzf on its socket, recording the actions it is sent."""
    actions: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            actions.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

        def address_string(self) -> str:
            return "fzf"

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    SOCKET.unlink(missing_ok=True)
    listening = Server(str(SOCKET), Handler)
    threading.Thread(target=listening.serve_forever, daemon=True).start()
    yield actions
    listening.shutdown()
    SOCKET.unlink(missing_ok=True)


def test_switching_to_the_picker_has_it_refresh(server: str, fzf: list[str]) -> None:
    window(server)
    window(server)
    assert fzf == []
    window(server)
    assert fzf == ["trigger(ctrl-r)"]


def test_showing_the_picker_from_another_app_has_it_refresh(server: str, fzf: list[str]) -> None:
    window(server)
    window(server, "show")
    assert fzf == ["trigger(ctrl-r)"]
