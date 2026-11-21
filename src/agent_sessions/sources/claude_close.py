"""Closing a running interactive Claude session by pressing C-d twice in its tmux pane.

That is how a person at the keyboard quits, and it is only done when it is
known to be safe. Claude was seen to behave like this (v2.1.309):

  - C-d on an empty input shows "Press Ctrl-D again to exit", and a second
    C-d exits, removing the process's registration under `sessions/`.
  - C-d on a draft does not exit, and deletes the character under the cursor.

So keys are only sent to an idle session whose input line is visibly empty,
in a pane that holds its process and is not in tmux copy-mode, and the second
C-d is only sent once the first has asked for it. Reading the input line off
the screen depends on how Claude draws it; when the screen does not look as
expected the close is refused rather than guessed at.
"""

import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import orjson

from agent_sessions.sources import claude

PROMPT = "❯"
RULE = "─"
AGAIN = "Press Ctrl-D again to exit"


class NotClosed(Exception):
    """The session was not closed."""


class Pane(Protocol):
    def describe(self, pane: str) -> tuple[int, bool] | None:
        """The pane's process id and whether it is in a mode such as copy-mode; None if absent."""
        ...

    def capture(self, pane: str) -> str: ...

    def send(self, pane: str, key: str) -> None: ...


class Tmux:
    """The tmux server Claude's registration refers to: the default one, unless told otherwise."""

    def __init__(self, socket: str | None = os.environ.get("AGENT_SESSIONS_TMUX_SOCKET")) -> None:
        self.prefix = ["tmux", *(["-L", socket] if socket else [])]

    def describe(self, pane: str) -> tuple[int, bool] | None:
        out = self._run(
            "display-message", "-p", "-t", pane, "#{pane_id} #{pane_pid} #{pane_in_mode}"
        )
        parts = out.split()
        if len(parts) != 3 or parts[0] != pane:
            return None
        return int(parts[1]), parts[2] != "0"

    def capture(self, pane: str) -> str:
        return self._run("capture-pane", "-p", "-t", pane)

    def send(self, pane: str, key: str) -> None:
        subprocess.run([*self.prefix, "send-keys", "-t", pane, key], check=True, timeout=5)

    def paste(self, pane: str, text: str) -> None:
        """`text` as one paste, bracketed if the program asked for that.

        Bracketed, a newline in it is part of the message rather than Enter.
        """
        buffer = "agent-sessions-send"
        subprocess.run(
            [*self.prefix, "load-buffer", "-b", buffer, "-"],
            input=text,
            text=True,
            check=True,
            timeout=5,
        )
        subprocess.run(
            [*self.prefix, "paste-buffer", "-p", "-d", "-b", buffer, "-t", pane],
            check=True,
            timeout=5,
        )

    def _run(self, *args: str) -> str:
        done = subprocess.run(
            [*self.prefix, *args], capture_output=True, text=True, check=False, timeout=5
        )
        return done.stdout if done.returncode == 0 else ""


@dataclass(frozen=True, slots=True)
class Registration:
    path: Path
    pid: int
    status: str
    kind: str
    pane: str


def ready(
    native_id: str,
    sessions_dir: Path,
    pane: Pane,
    ancestry: Callable[[int], bool] | None,
    refused: Callable[[str], Exception],
) -> Registration | None:
    """The session's registration, once it is known to be safe to type into its input.

    None if it is not running. `refused` makes the error raised when it is
    running but typing into it could do harm: it is busy, it is not
    interactive, its pane cannot be found or does not hold it, the pane is in
    copy-mode, or something is typed in its input.
    """
    reg = _registration(native_id, sessions_dir)
    if reg is None:
        return None
    if reg.kind != "interactive":
        raise refused(f"{native_id} is a {reg.kind} session, not an interactive one.")
    if reg.status != "idle":
        raise refused(f"{native_id} is {reg.status}: a turn is running.")
    described = pane.describe(reg.pane) if reg.pane else None
    if described is None:
        raise refused(
            f"The tmux pane {reg.pane or '(none recorded)'} of {native_id} was not found."
        )
    pane_pid, in_mode = described
    if not (ancestry or (lambda pid: _descends(pid, pane_pid)))(reg.pid):
        raise refused(f"Process {reg.pid} is not in tmux pane {reg.pane}.")
    if in_mode:
        raise refused(f"Tmux pane {reg.pane} is in copy-mode or another mode.")
    if not input_empty(pane.capture(reg.pane)):
        raise refused(f"The input of {native_id} is not visibly empty: it may hold a draft.")
    return reg


def close(
    native_id: str,
    sessions_dir: Path,
    transcript: Path,
    pane: Pane | None = None,
    wait: float = 10.0,
    ancestry: Callable[[int], bool] | None = None,
) -> None:
    """Quit a running session. Raises NotClosed, saying what if anything was done, if it cannot."""
    pane = pane or Tmux()
    reg = ready(native_id, sessions_dir, pane, ancestry, _unchanged)
    if reg is None:
        raise _unchanged(f"{native_id} is not running.")

    pane.send(reg.pane, "C-d")
    if not until(lambda: _asking_again(pane.capture(reg.pane)), 2.0):
        raise NotClosed(
            f"One C-d was sent to {native_id}'s empty input, and it did not ask for a second,"
            " so none was sent. Nothing else has been changed."
        )
    pane.send(reg.pane, "C-d")
    if not until(lambda: not claude._alive(reg.pid), wait):
        raise NotClosed(
            f"C-d C-d was sent to {native_id}, and it is still running after {wait:.0f}s."
        )
    if reg.path.exists():
        raise NotClosed(
            f"{native_id} exited but did not remove {reg.path},"
            " so its exit may not have been clean."
        )
    if not _complete(transcript):
        raise NotClosed(f"{native_id} exited, but the last line of {transcript} is incomplete.")


def _unchanged(reason: str) -> NotClosed:
    return NotClosed(f"{reason} Nothing has been changed.")


def started(pid: int) -> str:
    """When a process started, as `ps` says it in UTC, which is how Claude records `procStart`."""
    done = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TZ": "UTC"},
    )
    return " ".join(done.stdout.split())


def _registration(native_id: str, sessions_dir: Path) -> Registration | None:
    """This session's live registration. A pid that is gone, or now another process, is not it."""
    for path in sessions_dir.glob("*.json"):
        record = orjson.loads(path.read_bytes())
        if record.get("sessionId") != native_id or not claude._alive(record.get("pid")):
            continue
        if " ".join(str(record.get("procStart", "")).split()) != started(record["pid"]):
            continue
        return Registration(
            path=path,
            pid=record["pid"],
            status=str(record.get("status", "")),
            kind=str(record.get("kind", "")),
            pane=str(record.get("tmux", "")).rpartition(".")[2],
        )
    return None


def _descends(pid: int, ancestor: int) -> bool:
    while pid > 1:
        if pid == ancestor:
            return True
        done = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, check=False
        )
        if not done.stdout.strip():
            return False
        pid = int(done.stdout)
    return False


def input_empty(screen: str) -> bool:
    """The last prompt line holds nothing, and sits alone between two rules.

    The rule above may carry the session's title, as `──── title ─`, which
    Claude draws there once the session has one.
    """
    lines = screen.rstrip("\n").splitlines()
    at = [i for i, line in enumerate(lines) if line.startswith(PROMPT)]
    if not at:
        return False
    i = at[-1]
    if i == 0 or i + 1 >= len(lines):
        return False
    return (
        _rule(lines[i - 1], titled=True)
        and _rule(lines[i + 1])
        and not lines[i][len(PROMPT) :].strip()
    )


def _rule(line: str, titled: bool = False) -> bool:
    """A line of RULE, or with `titled`, also one with a title set into it."""
    return (TITLED_RULE if titled else BARE_RULE).fullmatch(line.strip()) is not None


BARE_RULE = re.compile(f"{RULE}+")
TITLED_RULE = re.compile(f"{RULE}+( .+ {RULE}+)?")


def _asking_again(screen: str) -> bool:
    return AGAIN in screen and input_empty(screen)


def _complete(transcript: Path) -> bool:
    lines = [line for line in transcript.read_bytes().splitlines() if line.strip()]
    if not lines:
        return True
    try:
        orjson.loads(lines[-1])
    except orjson.JSONDecodeError:
        return False
    return True


def until(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if condition():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
