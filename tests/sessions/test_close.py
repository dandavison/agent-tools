"""Closing a running Claude session the way a person at the keyboard would: C-d C-d.

The pane is faked. What the fake does with each key is what a real Claude was
seen to do: C-d on an empty input asks for a second, a second exits, and C-d
on a draft deletes the character under the cursor.
"""

import os
import time

import orjson
import pytest
from conftest import NATIVE, FakePane

from agent_sessions.sources import claude_close
from agent_sessions.sources.claude_close import NotClosed


def close(session: dict, pane: FakePane) -> None:
    claude_close.close(
        NATIVE, session["sessions"], session["transcript"], pane, wait=2.0, ancestry=lambda p: True
    )


def test_an_idle_session_with_nothing_typed_is_closed(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"])
    close(session, pane)
    assert pane.sent == ["C-d", "C-d"]
    assert session["process"].poll() is not None


def test_a_session_with_a_title_in_its_input_border_is_closed(session: dict) -> None:
    pane = FakePane(session["process"], session["registration"])
    pane.title = "fzf-session-search-picker"
    close(session, pane)
    assert pane.sent == ["C-d", "C-d"]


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
