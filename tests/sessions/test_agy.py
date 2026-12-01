"""Antigravity CLI (`agy`) transcript source."""

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson
import pytest

from agent_sessions import db, index, latest, query, resume, wormhole
from agent_sessions.models import Ran, Running, Said
from agent_sessions.sources.agy import AgySource

CONV = "64dbdef3-4381-4a62-874d-36fabd6ce1a7"
OTHER = "134834af-c506-408d-8513-9c77e58bfdbb"
SUBAGENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def stamp(at: int) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


def user_step(
    step: int, text: str, at: int = 1_785_000_000, wrapped: bool = True
) -> dict[str, Any]:
    content = (
        f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>"
        if wrapped
        else text
    )
    return {
        "step_index": step,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": stamp(at),
        "content": content,
    }


def planner_step(
    step: int,
    content: str = "",
    tool_calls: list[dict[str, Any]] | None = None,
    at: int = 1_785_000_010,
    model: str = "gemini-4-neon-medium",
    input_tokens: int = 1000,
    cache_read_tokens: int = 500,
    output_tokens: int = 80,
) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "step_index": step,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": stamp(at),
        "model": model,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "output_tokens": output_tokens,
    }
    if content:
        rec["content"] = content
    if tool_calls:
        rec["tool_calls"] = tool_calls
    return rec


def generic_step(step: int, content: str, at: int = 1_785_000_012) -> dict[str, Any]:
    return {
        "step_index": step,
        "source": "MODEL",
        "type": "GENERIC",
        "status": "DONE",
        "created_at": stamp(at),
        "content": content,
    }


def write_transcript(
    root: Path, conv_id: str, records: list[dict[str, Any]], mtime: int | None = None
) -> Path:
    path = root / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(orjson.dumps(r) + b"\n" for r in records))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def write_summaries(root: Path, rows: list[dict[str, Any]]) -> Path:
    db_path = root / "conversation_summaries.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id text PRIMARY KEY,
            title text NOT NULL DEFAULT '',
            workspace_uris text NOT NULL DEFAULT '[]',
            status text NOT NULL DEFAULT '',
            parent_conversation_id text NOT NULL DEFAULT '',
            nesting_depth integer NOT NULL DEFAULT 0
        )
        """
    )
    for r in rows:
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
            (
                r["conversation_id"],
                r.get("title", ""),
                orjson.dumps(r.get("workspace_uris", [])).decode(),
                r.get("status", "CASCADE_RUN_STATUS_IDLE"),
                r.get("parent_conversation_id", ""),
                r.get("nesting_depth", 0),
            ),
        )
    conn.commit()
    conn.close()
    return db_path


def test_discover_finds_top_level_transcripts_and_skips_subagents(tmp_path: Path) -> None:
    write_transcript(tmp_path, CONV, [user_step(0, "hello")])
    write_transcript(tmp_path, SUBAGENT, [user_step(0, "subagent task")])
    write_summaries(
        tmp_path,
        [
            {"conversation_id": CONV, "title": "Main"},
            {
                "conversation_id": SUBAGENT,
                "title": "Child",
                "parent_conversation_id": CONV,
                "nesting_depth": 1,
            },
        ],
    )
    source = AgySource(tmp_path)
    found = source.discover()
    assert [d.id for d in found] == [f"agy:{CONV}"]
    assert found[0].native_id == CONV


def test_discover_returns_empty_when_brain_dir_is_missing(tmp_path: Path) -> None:
    assert AgySource(tmp_path / "missing").discover() == []


def test_ingest_parses_session_metadata_nodes_and_tokens(tmp_path: Path) -> None:
    cwd = tmp_path / "src" / "agent-tools"
    cwd.mkdir(parents=True)
    path = write_transcript(
        tmp_path,
        CONV,
        [
            user_step(0, "Does search find agy sessions?", at=1_785_000_000),
            planner_step(
                1,
                tool_calls=[
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": '"rg latest ."',
                            "toolSummary": '"Search for latest"',
                        },
                    }
                ],
                at=1_785_000_005,
                input_tokens=1200,
                cache_read_tokens=300,
                output_tokens=50,
            ),
            generic_step(2, "src/agent_sessions/latest.py", at=1_785_000_006),
            planner_step(
                3,
                content="Claude only right now.",
                at=1_785_000_010,
                input_tokens=400,
                cache_read_tokens=1600,
                output_tokens=70,
            ),
        ],
    )
    write_summaries(
        tmp_path,
        [
            {
                "conversation_id": CONV,
                "title": "Search Compatibility",
                "workspace_uris": [f"file://{cwd}"],
            }
        ],
    )

    delta = AgySource(tmp_path).ingest(path)
    assert delta is not None
    s = delta.session
    assert s.id == f"agy:{CONV}"
    assert s.agent == "agy"
    assert s.native_id == CONV
    assert s.title == "Search Compatibility"
    assert s.cwd == str(cwd)
    assert s.model == "gemini-4-neon-medium"
    assert s.started_at == 1_785_000_000
    assert s.ended_at == 1_785_000_010
    assert s.n_user_turns == 1
    assert s.n_messages == 3
    assert s.context_tokens == 2000
    assert s.output_tokens == 120

    assert [(n.role, n.text) for n in delta.nodes] == [
        ("user", "Does search find agy sessions?"),
        ("assistant", ""),
        ("system", ""),
        ("assistant", "Claude only right now."),
    ]
    # Fixed-width uuids ensure no uuid is a prefix of another.
    uuids = [n.uuid for n in delta.nodes]
    assert len(set(uuids)) == 4
    assert all(not b.startswith(a) for a in uuids for b in uuids if a != b)


def test_ingest_falls_back_to_first_prompt_and_history_jsonl(tmp_path: Path) -> None:
    path = write_transcript(tmp_path, CONV, [user_step(0, "Fix the bug\nwith details")])
    (tmp_path / "history.jsonl").write_bytes(
        orjson.dumps({"conversationId": CONV, "workspace": "/Users/dan/src/demo"}) + b"\n"
    )
    delta = AgySource(tmp_path).ingest(path)
    assert delta is not None
    assert delta.session.title == "Fix the bug with details"
    assert delta.session.cwd == "/Users/dan/src/demo"


def test_ingest_returns_none_for_empty_or_system_only_transcript(tmp_path: Path) -> None:
    path = write_transcript(
        tmp_path,
        CONV,
        [{"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "init"}],
    )
    assert AgySource(tmp_path).ingest(path) is None


def test_blocks_pairs_tool_calls_with_generic_outputs_and_decodes_args(tmp_path: Path) -> None:
    path = write_transcript(
        tmp_path,
        CONV,
        [
            user_step(0, "Check status"),
            planner_step(
                1,
                tool_calls=[
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": '"git status"',
                            "toolSummary": '"Check git status"',
                            "WaitMsBeforeAsync": "5000",
                        },
                    }
                ],
            ),
            generic_step(2, "On branch main\nnothing to commit"),
            planner_step(3, content="Working tree is clean."),
        ],
    )
    source = AgySource(tmp_path)
    got = source.blocks(path)
    assert len(got) == 3
    assert got[0] == Said(role="user", text="Check status", uuid="s000000")
    assert got[1] == Ran(
        tool="run_command",
        input={
            "CommandLine": "git status",
            "toolSummary": "Check git status",
            "WaitMsBeforeAsync": 5000,
        },
        output="On branch main\nnothing to commit",
    )
    assert got[2] == Said(role="assistant", text="Working tree is clean.", uuid="s000003")

    rendered = "".join(source.render_blocks(got, tools=False, calls=True))
    assert "Check status" in rendered
    assert "- run_command: Check git status" in rendered
    assert "Working tree is clean." in rendered


def test_live_reads_presence_locks_and_summary_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    presence = tmp_path / "presence"
    presence.mkdir()
    write_summaries(
        tmp_path,
        [
            {"conversation_id": CONV, "status": "CASCADE_RUN_STATUS_RUNNING"},
            {"conversation_id": OTHER, "status": "CASCADE_RUN_STATUS_IDLE"},
        ],
    )
    lsof_out = (
        f"p1234\nn{presence}\nn{presence / f'{CONV}.lock'}\np5678\nn{presence / f'{OTHER}.lock'}\n"
    )
    source = AgySource(tmp_path)
    monkeypatch.setattr("agent_sessions.sources.agy._lsof_presence", lambda d: lsof_out)
    assert source.live() == {
        CONV: Running(pid=1234, status="busy"),
        OTHER: Running(pid=5678, status="idle"),
    }


def test_resume_command_and_resumable_from(tmp_path: Path) -> None:
    source = AgySource(tmp_path)
    assert source.resume_command(CONV) == f"agy --conversation {CONV}"
    assert source.resume_command(CONV, remote=True) == f"agy --conversation {CONV} --remote-control"
    assert (
        source.resume_command(CONV, prompt="keep going")
        == f"agy --conversation {CONV} -i 'keep going'"
    )
    assert source.resumable_from(tmp_path / "anything", "/some/dir") is True
    with pytest.raises(ValueError, match="fork"):
        source.resume_command(CONV, fork=True)


def test_index_search_and_latest_work_with_agy_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "src" / "agent-tools"
    cwd.mkdir(parents=True)
    write_transcript(
        tmp_path,
        CONV,
        [
            user_step(0, "Does search find agy sessions?", at=1_785_000_000),
            planner_step(1, content="It will once AgySource is wired in.", at=1_785_000_010),
        ],
        mtime=1_785_000_010,
    )
    write_summaries(
        tmp_path,
        [{"conversation_id": CONV, "title": "Agy search", "workspace_uris": [f"file://{cwd}"]}],
    )

    agy_source = AgySource(tmp_path)
    monkeypatch.setattr(agy_source, "live", lambda: {CONV: Running(pid=42, status="idle")})
    monkeypatch.setattr(index, "SOURCES", {"agy": agy_source})
    monkeypatch.setattr(
        wormhole,
        "worktrees",
        lambda: [wormhole.Worktree("agent-tools", str(cwd), repo="agent-tools")],
    )

    # latest finds running agy session by native_id (not path.stem)
    found = latest.latest(["agy"], n=5, running_only=True)
    assert len(found) == 1
    assert found[0].session["id"] == f"agy:{CONV}"
    assert found[0].running == "idle"
    assert found[0].pid == 42
    assert found[0].last == "It will once AgySource is wired in."

    # latest.transcript and latest.on_disk find by native_id prefix
    assert latest.on_disk(CONV[:8]) == ["agy"]
    assert latest.transcript(CONV[:8]) == (
        "agy",
        tmp_path / "brain" / CONV / ".system_generated" / "logs" / "transcript.jsonl",
    )

    # index + query.hits finds matching turn
    conn = db.connect(tmp_path / "index.db")
    index.sync(conn)
    hits = query.hits(conn, "AgySource", query.Filters(), 10)
    assert len(hits) == 1
    assert hits[0]["id"] == f"agy:{CONV}"
    assert hits[0]["point"] == "s000001"

    # resume.url builds wormhole request for agy session
    session_row = query.get(conn, f"agy:{CONV}")
    assert session_row is not None
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(wormhole, "run", lambda **kw: calls.append(kw))
    resumed = resume.resume(session_row)
    assert resumed.project == "agent-tools"
    assert calls[0]["pid"] == 42
    assert calls[0]["command"] == f"agy --conversation {CONV}"
