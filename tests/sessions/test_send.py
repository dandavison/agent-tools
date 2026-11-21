"""Sending a message into a running Claude session by pasting it into its input and pressing Enter.

The pane is faked, as for closing. What it does with a paste and with Enter is
what a real Claude was seen to do: a paste lands in the input as a draft, and
Enter submits the draft, leaving the input empty.
"""

import pytest
from conftest import NATIVE, FakePane

from agent_sessions.sources import claude_send
from agent_sessions.sources.claude_send import NotRunning, NotSent


class SendingPane(FakePane):
    def __init__(self, *args, pasted_lands: bool = True, enter_submits: bool = True, **kw):
        super().__init__(*args, **kw)
        self.pasted: list[str] = []
        self.submitted: list[str] = []
        self.pasted_lands = pasted_lands
        self.enter_submits = enter_submits

    def paste(self, pane: str, text: str) -> None:
        self.pasted.append(text)
        if self.pasted_lands:
            self.draft += text

    def send(self, pane: str, key: str) -> None:
        self.sent.append(key)
        if key == "Enter" and self.enter_submits and self.draft:
            self.submitted.append(self.draft)
            self.draft = ""


def send(session: dict, pane: SendingPane, message: str = "yes, go ahead") -> None:
    claude_send.send(NATIVE, session["sessions"], message, pane, wait=0.5, ancestry=lambda p: True)


def pane(session: dict, **kw) -> SendingPane:
    return SendingPane(session["process"], session["registration"], **kw)


def test_a_message_is_pasted_into_an_empty_input_and_submitted(session: dict) -> None:
    p = pane(session)
    send(session, p)
    assert p.pasted == ["yes, go ahead"]
    assert p.submitted == ["yes, go ahead"]


def test_a_message_of_several_lines_is_one_paste(session: dict) -> None:
    p = pane(session)
    send(session, p, "first line\nsecond line")
    assert p.submitted == ["first line\nsecond line"]


def test_a_draft_is_never_touched(session: dict) -> None:
    p = pane(session, draft="half a thought")
    with pytest.raises(NotSent, match="Nothing has been changed"):
        send(session, p)
    assert p.pasted == [] and p.sent == []


def test_a_busy_session_is_not_sent_to(session: dict) -> None:
    session["registration"].write_text(
        session["registration"].read_text().replace('"idle"', '"busy"')
    )
    p = pane(session)
    with pytest.raises(NotSent, match="busy"):
        send(session, p)
    assert p.pasted == []


def test_a_pane_in_copy_mode_is_not_sent_to(session: dict) -> None:
    p = pane(session)
    p.in_mode = True
    with pytest.raises(NotSent, match="copy-mode"):
        send(session, p)
    assert p.pasted == []


def test_a_session_that_is_not_running_says_so(session: dict) -> None:
    session["registration"].unlink()
    with pytest.raises(NotRunning):
        send(session, pane(session))


def test_enter_is_not_pressed_unless_the_paste_arrived(session: dict) -> None:
    p = pane(session, pasted_lands=False)
    with pytest.raises(NotSent, match="Enter was not pressed"):
        send(session, p)
    assert "Enter" not in p.sent


def test_a_message_left_in_the_input_is_reported(session: dict) -> None:
    p = pane(session, enter_submits=False)
    with pytest.raises(NotSent, match="still holds"):
        send(session, p)


def test_a_session_with_a_title_in_its_input_border_is_sent_to(session: dict) -> None:
    p = pane(session)
    p.title = "fzf-session-search-picker"
    send(session, p)
    assert p.submitted == ["yes, go ahead"]
