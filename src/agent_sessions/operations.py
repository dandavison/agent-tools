"""Closing a session, transferring one to the other account, and sending a message into one.

The CLI and the web UI both call these.
"""

import sqlite3
from pathlib import Path

from agent_sessions import attending, db, index, latest
from agent_sessions.resume import NotResumable
from agent_sessions.resume import resume as resume_session
from agent_sessions.sources import claude_close, claude_transfer
from agent_sessions.sources.claude import SESSIONS, ClaudeSource

BACKUPS = Path.home() / ".agent-sessions" / "transferred"


class Refused(Exception):
    """The operation did not happen. The message says whether anything was changed."""


def account_of(id: str) -> str:
    agent = id.partition(":")[0]
    return next(name for name, a in latest.ACCOUNTS.items() if a == agent)


def other_account(id: str) -> str:
    return next(
        name
        for name, agent in latest.ACCOUNTS.items()
        if name != account_of(id) and isinstance(index.SOURCES.get(agent), ClaudeSource)
    )


def close(conn: sqlite3.Connection, id: str) -> str:
    session, source = _claude(conn, id)
    try:
        claude_close.close(
            session["native_id"], source.root.parent / SESSIONS, Path(session["path"])
        )
    except claude_close.NotClosed as e:
        raise Refused(str(e)) from e
    return f"Closed {session['id']}."


def send(conn: sqlite3.Connection, id: str, message: str) -> str:
    """Start a session that is not running, with the message as its first prompt.

    A running session is refused: there is no supported way to put a message
    into a running session as if I had typed it.
    """
    session = latest.find(conn, id)
    if session is None:
        raise Refused(f"No single session matches {id!r}. Nothing has been changed.")
    source = index.SOURCES[session["agent"]]
    if session["native_id"] in source.live():
        raise Refused(f"{session['id']} is running. Nothing has been changed.")
    try:
        resumed = resume_session(session, prompt=message)
    except NotResumable as e:
        raise Refused(f"{e} The message was not sent.") from e
    return f"Started {session['id']} in {resumed.project} with the message."


def transfer(conn: sqlite3.Connection, id: str) -> str:
    """Move a session to the other account, and bring the index up to date with both."""
    session, source = _claude(conn, id)
    to = other_account(session["id"])
    destination = index.SOURCES[latest.ACCOUNTS[to]]
    if not isinstance(destination, ClaudeSource):
        raise Refused(f"The {to} account is not a Claude account. Nothing has been changed.")
    if attending.held(session["native_id"]):
        raise Refused(
            f"{session['id']} has a turn running from the control channel."
            " Nothing has been changed."
        )
    try:
        moved = claude_transfer.transfer(
            session["native_id"], source.root.parent, destination.root.parent, BACKUPS
        )
    except claude_transfer.Refused as e:
        raise Refused(str(e)) from e
    db.forget(conn, [session["id"]])
    index.sync(conn, [destination.name])
    return f"Transferred {session['id']} to {to}: {moved}"


def _claude(conn: sqlite3.Connection, id: str) -> tuple[dict, ClaudeSource]:
    session = latest.find(conn, id)
    if session is None:
        raise Refused(f"No single session matches {id!r}. Nothing has been changed.")
    source = index.SOURCES[session["agent"]]
    if not isinstance(source, ClaudeSource) or session["agent"] not in latest.ACCOUNTS.values():
        raise Refused(f"{session['id']} is not a Claude session. Nothing has been changed.")
    return session, source
