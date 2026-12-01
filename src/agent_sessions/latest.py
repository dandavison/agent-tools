"""The sessions most recently active, read from the transcripts rather than the index.

A sync takes seconds, and the session wanted here is usually one still being
written to, so the index would be behind on exactly the sessions this is for.
Reading a handful of transcripts on each request is cheap; the cost is that
each one is parsed whole, so a very long session makes the request slower.
"""

import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_sessions import index, query, wormhole
from agent_sessions.models import Block, Delta, Discovered, Ran, Said
from agent_sessions.sources import Source

# Which agent-sessions source each account is.
ACCOUNTS = {"work": "claude", "personal": "claude-personal", "agy": "agy"}
SHOWN = 5
# How many blocks from the end of each transcript are shown.
TAIL = 6


@dataclass(frozen=True, slots=True)
class Latest:
    session: dict
    # When the last user or assistant message was sent.
    active_at: int
    running: str
    tail: list[Block]
    # The process running it, if one is.
    pid: int | None = None

    @property
    def last(self) -> str:
        """The most recent prose in the transcript, from either side."""
        return next((b.text for b in reversed(self.tail) if isinstance(b, Said)), "")


def latest(agents: list[str], n: int = SHOWN, running_only: bool = False) -> list[Latest]:
    """The `n` sessions of these agents with the most recent messages, newest first.

    With `running_only`, only sessions that are running.

    Not ranked by file mtime: Claude appends records with no timestamp, such as
    the title and the mode, to sessions that finished long ago. Files are read
    newest-mtime first, and reading stops once no remaining file can hold a
    message newer than the `n` found, since a message is never newer than its
    file.
    """
    running = {a: index.SOURCES[a].live() for a in agents}
    found = sorted(
        (
            (index.SOURCES[a], d)
            for a in agents
            for d in index.SOURCES[a].discover()
            # Chosen before reading, since a running session can be one of many
            # less recently active than the newest that have finished.
            if not running_only or d.native_id in running[a]
        ),
        key=lambda pair: pair[1].mtime,
        reverse=True,
    )
    read: list[tuple[int, Source, Discovered, Delta]] = []
    for source, discovered in found:
        if len(read) >= n and discovered.mtime < sorted(r[0] for r in read)[-n]:
            break
        delta = source.ingest(discovered.path)
        if delta is None:
            continue
        stamps = [x.ts for x in delta.nodes if x.ts and x.role in ("user", "assistant")]
        if stamps:
            read.append((max(stamps), source, discovered, delta))
    newest = sorted(read, key=lambda r: r[0], reverse=True)[:n]

    attributor = wormhole.Attributor(wormhole.worktrees())
    out: list[Latest] = []
    for active_at, source, discovered, delta in newest:
        session = delta.session
        session.project = attributor.project_for(session.cwd)
        live = running[source.name].get(session.native_id)
        out.append(
            Latest(
                session=asdict(session),
                active_at=active_at,
                running=live.status if live else "",
                tail=source.blocks(discovered.path, tip=True)[-TAIL:],
                pid=live.pid if live else None,
            )
        )
    return out


def find(conn: sqlite3.Connection, id: str) -> dict | None:
    """A session from the index, syncing first if only its transcript knows it.

    The sessions this module shows are often ones no sync has seen yet, and so
    is the id Claude prints as it exits.
    """
    session = query.get(conn, id)
    if session is None and (agents := on_disk(id)):
        index.sync(conn, agents)
        session = query.get(conn, id)
    return session


def transcript(id: str) -> tuple[str, Path] | None:
    """The agent and transcript of the one session on disk whose native id starts with this id's."""
    agent, _, native_id = id.rpartition(":")
    found = [
        (name, discovered.path)
        for name, source in index.SOURCES.items()
        if agent in ("", name)
        for discovered in source.discover()
        if discovered.native_id.startswith(native_id)
    ]
    return found[0] if len(found) == 1 else None


def on_disk(id: str) -> list[str]:
    """The agents with a transcript whose native id starts with this id's."""
    agent, _, native_id = id.rpartition(":")
    return [
        name
        for name, source in index.SOURCES.items()
        if agent in ("", name)
        and any(found.native_id.startswith(native_id) for found in source.discover())
    ]


def doing(block: Ran) -> str:
    """A tool call in one line: the tool, and the argument that says what it was for."""
    for key in (
        "toolSummary",
        "CommandLine",
        "Path",
        "TargetFile",
        "Query",
        "Prompt",
        "description",
        "command",
        "file_path",
        "pattern",
        "url",
        "query",
        "prompt",
    ):
        if isinstance(value := block.input.get(key), str) and value:
            return f"{block.tool}: {' '.join(value.split())[:160]}"
    return block.tool
