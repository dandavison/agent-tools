"""Closing a running Claude session the way a person at the keyboard would: C-d C-d.

The pane is faked. What the fake does with each key is what a real Claude was
seen to do: C-d on an empty input asks for a second, a second exits, and C-d
on a draft deletes the character under the cursor.
"""

import os
import subprocess
import time
from pathlib import Path

import orjson
import pytest

from agent_sessions.sources import claude_close
from agent_sessions.sources.claude_close import NotClosed

NATIVE = "7e90a7c6-ce43-4dfd-9d7c-8eb01ac7ccf2"
RULE = "─" * 40


def screen(draft: str = "", hint: str = "") -> str:
    return "\n".join(["some output", RULE, f"❯ {draft}", RULE, f"  {hint}", "  status line"])


class FakePane:
    def __init__(self, process: subprocess.Popen, registration: Path, draft: str = "") -> None:
        self.process = process
        self.registration = registration
        self.draft = draft
        self.hint = ""
        self.sent: list[str] = []
        self.in_mode = False
        self.pane_pid = os.getpid()

    def describe(self, pane: str) -> tuple[int, bool] | None:
        return (self.pane_pid, self.in_mode) if pane == "%48" else None

    def capture(self, pane: str) -> str:
        return screen(self.draft, self.hint)

    def send(self, pane: str, key: str) -> None:
        self.sent.append(key)
        if self.draft:
            self.draft = self.draft[:-1]
        elif self.hint:
            self.registration.unlink()
            self.process.terminate()
            self.process.wait()
        else:
            self.hint = "Press Ctrl-D again to exit"


@pytest.fixture
def session(tmp_path: Path):
    """A process standing in for Claude, registered the way Claude registers itself."""
    process = subprocess.Popen(["sleep", "60"])
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    registration = sessions / f"{process.pid}.json"
    registration.write_bytes(
        orjson.dumps(
            {
                "pid": process.pid,
                "sessionId": NATIVE,
                "status": "idle",
                "kind": "interactive",
                "tmux": "0:@41.%48",
                "procStart": claude_close.started(process.pid),
            }
        )
    )
    transcript = tmp_path / f"{NATIVE}.jsonl"
    transcript.write_bytes(b'{"type": "user"}\n')
    yield {
        "process": process,
        "sessions": sessions,
        "registration": registration,
        "transcript": transcript,
    }
    if process.poll() is None:
        process.terminate()
        process.wait()


def close(session: dict, pane: FakePane) -> None:
    claude_close.close(
        NATIVE, session["sessions"], session["transcript"], pane, wait=2.0, ancestry=lambda p: True
    )


def test_an_idle_session_with_nothing_typed_is_closed(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"])
    close(session, pane)
    assert pane.sent == ["C-d", "C-d"]
    assert session["process"].poll() is not None


def test_a_draft_is_never_touched(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"], draft="half a thought")
    with pytest.raises(NotClosed) as refused:
        close(session, pane)
    assert pane.sent == []
    assert pane.draft == "half a thought"
    assert "nothing" in str(refused.value).lower()


def test_a_busy_session_is_not_interrupted(session: dict) -> None:
    record = orjson.loads(session["registration"].read_bytes())
    session["registration"].write_bytes(orjson.dumps(record | {"status": "busy"}))
    pane = FakePane(session["process"], session["registration"])
    with pytest.raises(NotClosed, match="busy"):
        close(session, pane)
    assert pane.sent == []


def test_a_pane_in_copy_mode_is_not_sent_keys(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"])
    pane.in_mode = True
    with pytest.raises(NotClosed):
        close(session, pane)
    assert pane.sent == []


def test_a_pane_that_is_not_where_the_process_is_is_not_sent_keys(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"])
    with pytest.raises(NotClosed, match="pane"):
        claude_close.close(
            NATIVE,
            session["sessions"],
            session["transcript"],
            pane,
            wait=2.0,
            ancestry=lambda p: False,
        )
    assert pane.sent == []


def test_a_session_that_is_not_running_is_not_closed(session: dict) -> None:
    session["registration"].unlink()
    pane = FakePane(session["process"], session["registration"])
    with pytest.raises(NotClosed, match="not running"):
        close(session, pane)
    assert pane.sent == []


def test_a_recycled_pid_is_not_taken_for_the_session(session: dict) -> None:
    record = orjson.loads(session["registration"].read_bytes())
    session["registration"].write_bytes(
        orjson.dumps(record | {"procStart": "Mon Jan  1 00:00:00 2001"})
    )
    pane = FakePane(session["process"], session["registration"])
    with pytest.raises(NotClosed, match="not running"):
        close(session, pane)
    assert pane.sent == []


class Unanswering(FakePane):
    """A first C-d that does not ask for a second."""

    def send(self, pane: str, key: str) -> None:
        self.sent.append(key)


class Unregistered(FakePane):
    """A process that exits on the second C-d without removing its registration."""

    def send(self, pane: str, key: str) -> None:
        self.sent.append(key)
        if self.hint:
            self.process.terminate()
            self.process.wait()
        else:
            self.hint = "Press Ctrl-D again to exit"


def test_no_second_key_unless_the_first_asked_for_it(session: dict) -> None:
    pane = Unanswering(session["process"], session["registration"])
    with pytest.raises(NotClosed):
        close(session, pane)
    assert pane.sent == ["C-d"]


def test_a_process_that_exits_without_unregistering_is_reported(session: dict) -> None:
    pane = Unregistered(session["process"], session["registration"])
    with pytest.raises(NotClosed, match="clean"):
        close(session, pane)


def test_started_reads_the_process_start_time() -> None:
    assert claude_close.started(os.getpid())
    assert time.strptime(claude_close.started(os.getpid()), "%a %b %d %H:%M:%S %Y")
