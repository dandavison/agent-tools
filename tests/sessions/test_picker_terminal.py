"""The latest picker driven in a terminal: real fzf in tmux, typed at like a person.

What the session commands are asked to do is recorded rather than done, so no
session is touched. These catch what the fzf command line alone cannot show:
keys fzf ignores, actions that never run, arguments split by the shell.
"""

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import orjson
import pytest
from conftest import assistant, text_block, user

from agent_sessions.sources.claude import encode

pytestmark = pytest.mark.skipif(
    not (shutil.which("tmux") and shutil.which("fzf")), reason="needs tmux and fzf"
)

HARNESS = Path(__file__).with_name("picker-under-test")
NOW = int(time.time())


def native(n: int) -> str:
    return f"{n:08d}-0000-0000-0000-000000000000"


def transcript(root: Path, cwd: Path, n: int, said: str, at: int) -> None:
    path = root / encode(str(cwd)) / f"{native(n)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")
    kw: dict[str, Any] = {"sessionId": native(n), "cwd": str(cwd), "timestamp": stamp}
    records = [user("u1", None, said, **kw), assistant("a1", "u1", [text_block("ok")], **kw)]
    path.write_bytes(b"\n".join(orjson.dumps(r) for r in records))
    os.utime(path, (at, at))


class Picker:
    """The picker running in its own tmux server."""

    def __init__(self, tmp_path: Path, env: dict[str, str]) -> None:
        self.log = tmp_path / "asked"
        self.socket = f"picker-test-{os.getpid()}-{id(self)}"
        stub = tmp_path / "agent-sessions"
        stub.write_text(
            "#!/bin/sh\n"
            'case "$1" in send|resume) ;; *) exit 0 ;; esac\n'
            f'{{ echo "$#"; for a in "$@"; do echo "$a"; done; }} >> {self.log}\n'
        )
        stub.chmod(0o755)
        environment = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CLAUDECODE", "CLAUDE_CODE", "AI_AGENT", "TMUX", "FZF_DEFAULT_OPTS")
        } | {"PICKER_HOME": str(tmp_path), "PICKER_SESSIONS": str(stub), **env}
        self.tmux(
            "new-session",
            "-d",
            "-x",
            "160",
            "-y",
            "30",
            f"{sys.executable} {HARNESS}",
            env=environment,
        )
        self.until(lambda: "title of" in self.screen() or "ok" in self.screen(), "the rows")

    def tmux(self, *args: str, env: dict[str, str] | None = None) -> str:
        return subprocess.run(
            ["tmux", "-L", self.socket, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env=env,
        ).stdout

    def screen(self) -> str:
        return self.tmux("capture-pane", "-p")

    def key(self, *keys: str) -> None:
        self.tmux("send-keys", *keys)
        time.sleep(0.2)

    def type(self, text: str, pause: float = 0.08) -> None:
        """One character at a time, as a person types."""
        for ch in text:
            self.tmux("send-keys", "-l", ch)
            time.sleep(pause)

    def asked(self) -> list[list[str]]:
        """Each command the picker ran in place of `agent sessions`, as its arguments."""
        if not self.log.exists():
            return []
        lines, commands = self.log.read_text().splitlines(), []
        while lines:
            n = int(lines.pop(0))
            commands.append(lines[:n])
            lines = lines[n:]
        return commands

    def until(self, condition, what: str, seconds: float = 10.0) -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError(f"no {what} after {seconds}s:\n{self.screen()}")
            time.sleep(0.1)

    def close(self) -> None:
        self.tmux("kill-server")


@pytest.fixture
def start(tmp_path: Path) -> Iterator:
    cwd = tmp_path / "src" / "wormhole"
    cwd.mkdir(parents=True)
    transcript(tmp_path / "work" / "projects", cwd, 1, "the older question", NOW - 600)
    transcript(tmp_path / "personal" / "projects", cwd, 2, "the newer question", NOW - 60)
    started: list[Picker] = []

    def starting(**env: str) -> Picker:
        """Showing sessions not running too, which most tests are about, unless told otherwise."""
        started.append(Picker(tmp_path, {"PICKER_TOGGLES": '{"others": "shown"}'} | env))
        return started[-1]

    yield starting
    for picker in started:
        picker.close()


def test_enter_goes_to_the_selected_session_and_leaves_the_picker_running(start) -> None:
    picker = start()
    picker.key("Enter")
    picker.until(picker.asked, "resume")
    assert picker.asked() == [["resume", f"claude-personal:{native(2)}"]]
    time.sleep(0.5)
    assert "the newer question" in picker.screen()


def test_ctrl_s_searches_what_was_said_and_esc_goes_back_to_the_list(start) -> None:
    picker = start()
    picker.key("C-s")
    picker.until(lambda: "search>" in picker.screen(), "the search prompt")
    picker.type("older")
    picker.until(
        lambda: (
            "the older question" in picker.screen() and "the newer question" not in picker.screen()
        ),
        "the search's one match",
    )
    picker.key("Escape")
    picker.until(
        lambda: "search>" not in picker.screen() and "the newer question" in picker.screen(),
        "the list again",
    )


def test_enter_on_a_search_match_goes_to_its_session(start) -> None:
    picker = start()
    picker.key("C-s")
    picker.until(lambda: "search>" in picker.screen(), "the search prompt")
    picker.type("older")
    picker.until(lambda: "the newer question" not in picker.screen(), "the search's one match")
    picker.key("Enter")
    picker.until(picker.asked, "resume")
    assert picker.asked() == [["resume", f"claude:{native(1)}"]]


def test_alt_s_on_a_running_session_goes_to_it(start, tmp_path: Path) -> None:
    sessions = tmp_path / "personal" / "sessions"
    sessions.mkdir()
    registration = {"pid": os.getpid(), "sessionId": native(2), "status": "idle"}
    (sessions / "1.json").write_bytes(orjson.dumps(registration))
    picker = start()
    picker.key("M-s")
    picker.until(picker.asked, "resume")
    assert picker.asked() == [["resume", f"claude-personal:{native(2)}"]]
    assert "send>" not in picker.screen()


def test_alt_s_sends_what_was_typed_as_one_message(start) -> None:
    picker = start()
    picker.key("Down")
    picker.key("M-s")
    picker.type("p and w (at the bottom) should toggle")
    picker.key("Enter")
    picker.until(picker.asked, "send")
    assert picker.asked() == [
        ["send", f"claude:{native(1)}", "p and w (at the bottom) should toggle"]
    ]


def test_the_message_is_edited_with_readline_keys(start) -> None:
    picker = start()
    picker.key("M-s")
    picker.type("the quick brown")
    picker.key("C-w")
    picker.type("fox")
    picker.key("C-a")
    picker.key("C-k")
    picker.type("final message")
    picker.key("Enter")
    picker.until(picker.asked, "send")
    assert picker.asked()[0][2] == "final message"


def test_typing_while_the_list_refreshes_loses_nothing(start) -> None:
    """Reading the rows is slow when there are many transcripts; a refresh must not eat keys."""
    picker = start(PICKER_DELAY="0.8")
    picker.key("C-r")
    picker.key("M-s")
    message = "every key typed while the list is refreshed arrives"
    picker.type(message)
    picker.key("Enter")
    picker.until(picker.asked, "send", seconds=15)
    assert picker.asked()[0][2] == message


def test_esc_while_writing_a_message_sends_nothing_and_goes_back(start) -> None:
    picker = start()
    picker.key("M-s")
    picker.type("never mind")
    picker.key("Escape")
    picker.until(lambda: "send>" not in picker.screen(), "return to filtering")
    picker.key("Enter")
    picker.until(picker.asked, "resume")
    assert [command[0] for command in picker.asked()] == ["resume"]


@pytest.fixture
def wormhole() -> Iterator[tuple[str, list[dict[str, str]]]]:
    """A stand-in for wormhole that records what it is asked to run in a terminal."""
    asked: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            url = urlparse(self.path)
            if url.path == "/terminal/run":
                asked.append({k: v[0] for k, v in parse_qs(url.query).items()})
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("localhost", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield str(server.server_address[1]), asked
    server.shutdown()


def test_enter_asks_wormhole_to_start_a_session_not_running(
    start, wormhole, tmp_path: Path
) -> None:
    port, asked = wormhole
    picker = start(PICKER_PROJECT=str(tmp_path / "src" / "wormhole"), WORMHOLE_PORT=port)
    picker.key("Enter")
    picker.until(lambda: asked, "a request to wormhole")
    [request] = asked
    assert request["project"] == "wormhole"
    assert request["cmd"].endswith(f"claude -r {native(2)}")
    assert "pid" not in request
    assert picker.asked() == []


def test_enter_asks_wormhole_to_focus_a_running_session(start, wormhole, tmp_path: Path) -> None:
    sessions = tmp_path / "personal" / "sessions"
    sessions.mkdir()
    registration = {"pid": os.getpid(), "sessionId": native(2), "status": "idle"}
    (sessions / "1.json").write_bytes(orjson.dumps(registration))
    port, asked = wormhole
    picker = start(PICKER_PROJECT=str(tmp_path / "src" / "wormhole"), WORMHOLE_PORT=port)
    picker.key("Enter")
    picker.until(lambda: asked, "a request to wormhole")
    assert asked[0]["pid"] == str(os.getpid())


def test_a_change_to_its_code_restarts_the_picker_as_it_was(start, tmp_path: Path) -> None:
    """A picker runs for days; after an upgrade its rows must still be shown as they are made."""
    watched = tmp_path / "code.py"
    watched.write_text("")
    picker = start(PICKER_WATCH=str(watched))
    picker.key("M-p")
    picker.type("newer")
    picker.until(lambda: picker.screen().rstrip().endswith("p others"), "personal only")
    later = time.time() + 60
    os.utime(watched, (later, later))
    picker.key("C-r")
    starts = tmp_path / "starts"
    picker.until(lambda: starts.read_text().count("started") == 2, "a restart")
    picker.until(lambda: "the newer question" in picker.screen(), "the rows")
    screen = picker.screen()
    assert "> newer" in screen
    assert screen.rstrip().endswith("p others")
    assert "the older question" not in screen


def test_alt_p_alt_w_and_alt_a_choose_the_accounts(start) -> None:
    picker = start()

    def showing(ending: str, older: bool, newer: bool) -> bool:
        """The mode line is set before the rows are reloaded, so wait for both."""
        screen = picker.screen()
        return (
            screen.rstrip().endswith(ending)
            and ("the older question" in screen) == older
            and ("the newer question" in screen) == newer
        )

    picker.key("M-w")
    picker.until(lambda: showing(" w others", older=True, newer=False), "work only")
    picker.key("M-p")
    picker.until(lambda: showing(" p others", older=False, newer=True), "personal only")
    picker.key("M-a")
    picker.until(lambda: showing("p w others", older=True, newer=True), "both")


def test_only_running_sessions_are_shown_until_alt_comma(start, tmp_path: Path) -> None:
    sessions = tmp_path / "personal" / "sessions"
    sessions.mkdir()
    registration = {"pid": os.getpid(), "sessionId": native(2), "status": "idle"}
    (sessions / "1.json").write_bytes(orjson.dumps(registration))
    picker = start(PICKER_TOGGLES="{}")
    assert "the newer question" in picker.screen()
    assert "the older question" not in picker.screen()
    assert picker.screen().rstrip().endswith("p w")
    picker.key("M-,")
    picker.until(lambda: "the older question" in picker.screen(), "the others")
    assert picker.screen().rstrip().endswith("p w others")


def test_a_refresh_asked_for_on_its_socket_shows_what_has_changed(start, tmp_path: Path) -> None:
    """As switching to the picker's window does, so that it is current when seen."""
    socket = Path(f"/tmp/picker-test-{os.getpid()}.sock")
    picker = start(FZFUI_LISTEN=str(socket))
    transcript(tmp_path / "work" / "projects", tmp_path / "src" / "wormhole", 3, "brand new", NOW)
    subprocess.run(
        [
            "curl",
            "-sf",
            "--unix-socket",
            str(socket),
            "-XPOST",
            "localhost",
            "-d",
            "trigger(ctrl-r)",
        ],
        check=True,
        timeout=5,
    )
    picker.until(lambda: "brand new" in picker.screen(), "the new session")
