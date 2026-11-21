"""Sending a message into a running interactive Claude session, as typing it there would.

The message is pasted into the session's input and Enter is pressed, under the
conditions closing a session has: an idle interactive session whose input line
is visibly empty, in a pane that holds its process and is not in copy-mode.
The paste is bracketed when Claude has asked for that, so a message of several
lines is one message rather than several submissions. Enter is only pressed
once the paste is seen in the input.

A busy session is refused. Claude may queue a message submitted mid-turn, but
that has not been checked, so it is not relied on.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from agent_sessions.sources import claude_close
from agent_sessions.sources.claude_close import input_empty, until


class NotSent(Exception):
    """The message was not sent. The message says whether anything was changed."""


class NotRunning(NotSent):
    """The session is not running, so there is no input to send into."""


class Pane(claude_close.Pane, Protocol):
    def paste(self, pane: str, text: str) -> None: ...


def send(
    native_id: str,
    sessions_dir: Path,
    message: str,
    pane: Pane | None = None,
    wait: float = 5.0,
    ancestry: Callable[[int], bool] | None = None,
) -> None:
    """Submit `message` to a running session. Raises NotSent, saying what was done, if it cannot."""
    pane = pane or claude_close.Tmux()
    reg = claude_close.ready(native_id, sessions_dir, pane, ancestry, _unchanged)
    if reg is None:
        raise NotRunning(f"{native_id} is not running.")
    pane.paste(reg.pane, message)
    if not until(lambda: not input_empty(pane.capture(reg.pane)), wait):
        raise NotSent(
            f"The message was pasted into tmux pane {reg.pane} but did not appear in the"
            f" input of {native_id}, so Enter was not pressed. Look at the pane before"
            " sending again."
        )
    pane.send(reg.pane, "Enter")
    if not until(lambda: input_empty(pane.capture(reg.pane)), wait):
        raise NotSent(
            f"Enter was pressed in {native_id}, but its input still holds the message"
            f" after {wait:.0f}s."
        )


def _unchanged(reason: str) -> NotSent:
    return NotSent(f"{reason} Nothing has been changed.")
