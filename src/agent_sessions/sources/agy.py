"""Antigravity CLI (`agy`) transcripts.

Each conversation lives under `~/.gemini/antigravity-cli/brain/<id>/`, with its
transcript at `.system_generated/logs/transcript.jsonl`. Titles, workspace paths
and run status come from `conversation_summaries.db`, and live processes hold
lock files under `presence/<id>.lock`.
"""

import re
import shlex
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import orjson

from agent_sessions import display
from agent_sessions.models import (
    Block,
    Boundary,
    Delta,
    Discovered,
    Node,
    Ran,
    Running,
    Said,
    Session,
)

CONFIG_DIR = Path.home() / ".gemini" / "antigravity-cli"

TITLE_LIMIT = 120
CALL_WIDTH = 120
CALL_INPUTS = (
    "toolSummary",
    "CommandLine",
    "Path",
    "TargetFile",
    "Query",
    "SearchPath",
    "Prompt",
    "Description",
    "Url",
    "description",
    "file_path",
    "pattern",
    "url",
    "query",
    "command",
    "prompt",
)

USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Summary:
    title: str
    cwd: str | None
    status: str
    is_sidechain: bool


class AgySource:
    """Antigravity CLI conversations under one app data directory."""

    remote_home = ""

    def __init__(self, root: Path = CONFIG_DIR, name: str = "agy") -> None:
        self.root = root
        self.name = name

    def discover(self) -> list[Discovered]:
        brain = self.root / "brain"
        if not brain.is_dir():
            return []
        summaries = _summaries(self.root / "conversation_summaries.db")
        out: list[Discovered] = []
        for path in sorted(brain.glob("*/.system_generated/logs/transcript.jsonl")):
            native_id = _native_id(path)
            summary = summaries.get(native_id)
            if summary and summary.is_sidechain:
                continue
            stat = path.stat()
            out.append(
                Discovered(
                    id=f"{self.name}:{native_id}",
                    path=path,
                    size=stat.st_size,
                    mtime=int(stat.st_mtime),
                )
            )
        return out

    def ingest(self, path: Path) -> Delta | None:
        records = _read(path)
        native_id = _native_id(path)
        summary = _summary_for(self.root / "conversation_summaries.db", native_id)
        cwd = (
            summary.cwd
            if summary and summary.cwd
            else _history_cwd(self.root / "history.jsonl", native_id)
        )
        return parse(path, records, self.name, summary=summary, cwd=cwd)

    def live(self) -> dict[str, Running]:
        presence = self.root / "presence"
        if not presence.is_dir():
            return {}
        pids = _presence_pids(_lsof_presence(presence), presence)
        if not pids:
            return {}
        summaries = _summaries(self.root / "conversation_summaries.db")
        return {
            conv_id: Running(
                pid=pid,
                status="busy"
                if (s := summaries.get(conv_id)) and s.status == "CASCADE_RUN_STATUS_RUNNING"
                else "idle",
            )
            for conv_id, pid in pids.items()
        }

    def render_blocks(self, chosen: list[Block], tools: bool, calls: bool = False) -> Iterator[str]:
        return render_blocks(chosen, tools=tools, calls=calls)

    def blocks(
        self,
        path: Path,
        since: str = "",
        tip: bool = False,
        whole: bool = False,
        through: str = "",
    ) -> list[Block]:
        return blocks(_read(path), since=since, through=through)

    def leaf(self, path: Path) -> str:
        records = _read(path)
        return _step_uuid(records[-1], len(records) - 1) if records else ""

    def resume_command(
        self, native_id: str, fork: bool = False, remote: bool = False, prompt: str = ""
    ) -> str:
        if fork:
            raise ValueError("agy does not support forking a session")
        argv = ["agy", "--conversation", native_id]
        if remote:
            argv.append("--remote-control")
        if prompt:
            argv.extend(["-i", prompt])
        return shlex.join(argv)

    def spent(self, path: Path) -> float:
        return 0.0

    def turn_command(self, native_id: str) -> list[str]:
        raise NotImplementedError("agy does not support headless turns on stdin")

    def resumable_from(self, path: Path, cwd: str) -> bool:
        return True

    def locate(self, native_id: str) -> Path | None:
        path = self.root / "brain" / native_id / ".system_generated" / "logs" / "transcript.jsonl"
        return path if path.is_file() else None

    def retitle(self, path: Path, title: str) -> None:
        raise NotImplementedError("agy does not support retitling transcripts on disk")

    def expunge(self, path: Path, into: Path) -> Path:
        raise NotImplementedError("agy does not support expunging sessions")

    def fork_at(self, path: Path, at_uuid: str) -> str:
        raise NotImplementedError("agy does not support forking at a turn")


def _native_id(path: Path) -> str:
    """`<root>/brain/<conv-id>/.system_generated/logs/transcript.jsonl` -> `<conv-id>`."""
    return path.parents[2].name


def _step_uuid(record: dict[str, Any], seq: int) -> str:
    step = record.get("step_index")
    n = step if isinstance(step, int) else seq
    return f"s{n:06d}"


def _read(path: Path) -> list[dict[str, Any]]:
    """Read JSONL records, tolerating a last line still being written."""
    records: list[dict[str, Any]] = []
    with path.open("rb") as f:
        lines = [line for line in f if line.strip()]
    for line in lines[:-1]:
        records.append(orjson.loads(line))
    if lines:
        with suppress(orjson.JSONDecodeError):
            records.append(orjson.loads(lines[-1]))
    return records


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=1.0)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _summaries(db_path: Path) -> dict[str, Summary]:
    if not db_path.is_file():
        return {}
    conn = _connect_ro(db_path)
    try:
        rows = conn.execute(
            "SELECT conversation_id, title, workspace_uris, status,"
            " parent_conversation_id, nesting_depth FROM conversation_summaries"
        ).fetchall()
    finally:
        conn.close()
    return {
        row[0]: Summary(
            title=row[1] or "",
            cwd=_workspace_cwd(row[2]),
            status=row[3] or "",
            is_sidechain=bool(row[4]) or bool(row[5]),
        )
        for row in rows
    }


def _summary_for(db_path: Path, native_id: str) -> Summary | None:
    if not db_path.is_file():
        return None
    conn = _connect_ro(db_path)
    try:
        row = conn.execute(
            "SELECT title, workspace_uris, status, parent_conversation_id, nesting_depth"
            " FROM conversation_summaries WHERE conversation_id = ?",
            (native_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return Summary(
        title=row[0] or "",
        cwd=_workspace_cwd(row[1]),
        status=row[2] or "",
        is_sidechain=bool(row[3]) or bool(row[4]),
    )


def _workspace_cwd(workspace_uris: str | None) -> str | None:
    if not workspace_uris:
        return None
    try:
        uris = orjson.loads(workspace_uris)
    except orjson.JSONDecodeError:
        return None
    if not isinstance(uris, list):
        return None
    for uri in uris:
        if isinstance(uri, str) and uri.startswith("file://"):
            return unquote(urlparse(uri).path)
    return None


def _history_cwd(history_path: Path, native_id: str) -> str | None:
    if not history_path.is_file():
        return None
    found: str | None = None
    with history_path.open("rb") as f:
        for line in f:
            if native_id.encode() not in line:
                continue
            with suppress(orjson.JSONDecodeError):
                rec = orjson.loads(line)
                if rec.get("conversationId") == native_id and isinstance(rec.get("workspace"), str):
                    found = rec["workspace"]
    return found


def parse(
    path: Path,
    records: list[dict[str, Any]],
    agent: str = "agy",
    summary: Summary | None = None,
    cwd: str | None = None,
) -> Delta | None:
    if not records:
        return None

    native_id = _native_id(path)
    session_id = f"{agent}:{native_id}"
    dag: list[Node] = []
    prev_uuid: str | None = None
    model: str | None = None
    context_tokens = 0
    output_tokens = 0
    n_messages = 0

    for seq, rec in enumerate(records):
        uuid = _step_uuid(rec, seq)
        role = _role(rec)
        text = _text(rec)
        ts = _epoch(rec.get("created_at"))
        ctx = 0
        if rec.get("type") == "PLANNER_RESPONSE":
            n_messages += 1
            if m := rec.get("model"):
                model = str(m)
            ctx = int(rec.get("input_tokens") or 0) + int(rec.get("cache_read_tokens") or 0)
            if ctx:
                context_tokens = ctx
            output_tokens += int(rec.get("output_tokens") or 0)
        elif rec.get("type") == "USER_INPUT":
            n_messages += 1

        dag.append(
            Node(
                session_id=session_id,
                uuid=uuid,
                parent_uuid=prev_uuid,
                seq=seq,
                role=role,
                ts=ts,
                text=text,
                context_tokens=ctx,
            )
        )
        prev_uuid = uuid

    if n_messages == 0:
        return None

    stamps = [n.ts for n in dag if n.ts is not None]
    title = (summary.title if summary and summary.title else None) or _title_from(dag)
    session = Session(
        id=session_id,
        agent=agent,
        native_id=native_id,
        path=str(path),
        cwd=cwd,
        title=title,
        model=model,
        started_at=min(stamps, default=None),
        ended_at=max(stamps, default=None),
        n_user_turns=sum(1 for n in dag if n.role == "user" and n.text),
        n_messages=n_messages,
        context_tokens=context_tokens,
        output_tokens=output_tokens,
        leaf_uuid=dag[-1].uuid,
        is_sidechain=summary.is_sidechain if summary else False,
        file_mtime=int(path.stat().st_mtime),
    )
    return Delta(session=session, nodes=dag)


def _role(record: dict[str, Any]) -> str:
    kind = record.get("type")
    if kind == "USER_INPUT":
        return "user"
    if kind == "PLANNER_RESPONSE":
        return "assistant"
    return "system"


def _text(record: dict[str, Any]) -> str:
    kind = record.get("type")
    content = record.get("content")
    if not isinstance(content, str) or not content.strip():
        return ""
    if kind == "USER_INPUT":
        match = USER_REQUEST_RE.search(content)
        return match.group(1).strip() if match else content.strip()
    if kind == "PLANNER_RESPONSE":
        return content.strip()
    return ""


def _title_from(dag: list[Node]) -> str | None:
    first = next((n.text for n in dag if n.role == "user" and n.text), None)
    return " ".join(first.split())[:TITLE_LIMIT] if first else None


def _epoch(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    return int(datetime.fromisoformat(timestamp).timestamp())


def blocks(records: list[dict[str, Any]], since: str = "", through: str = "") -> list[Block]:
    indexed = [(_step_uuid(rec, seq), rec) for seq, rec in enumerate(records)]
    if through and not any(uuid == through for uuid, _ in indexed):
        raise KeyError(f"{through} is not in this transcript")
    if since:
        for i, (uuid, _) in enumerate(indexed):
            if uuid == since:
                indexed = indexed[i + 1 :]
                break

    out: list[Block] = []
    i = 0
    while i < len(indexed):
        uuid, rec = indexed[i]
        kind = rec.get("type")
        if kind == "USER_INPUT":
            if text := _text(rec):
                out.append(Said(role="user", text=text, uuid=uuid))
            i += 1
        elif kind == "PLANNER_RESPONSE":
            if text := _text(rec):
                out.append(Said(role="assistant", text=text, uuid=uuid))
            calls = rec.get("tool_calls") or []
            i += 1
            for call in calls:
                output = ""
                if i < len(indexed) and indexed[i][1].get("type") == "GENERIC":
                    content = indexed[i][1].get("content")
                    output = content if isinstance(content, str) else ""
                    i += 1
                out.append(
                    Ran(
                        tool=str(call.get("name", "")),
                        input=_decode_args(call.get("args")),
                        output=output,
                    )
                )
        else:
            i += 1
    return out


def _decode_args(raw: Any) -> dict[str, object]:
    if not isinstance(raw, dict):
        return {}
    decoded: dict[str, object] = {}
    for key, value in raw.items():
        if isinstance(value, str):
            try:
                decoded[str(key)] = orjson.loads(value)
            except orjson.JSONDecodeError:
                decoded[str(key)] = value
        else:
            decoded[str(key)] = value
    return decoded


def render_blocks(chosen: list[Block], tools: bool, calls: bool = False) -> Iterator[str]:
    listing = False
    for block in chosen:
        if calls and not tools and isinstance(block, Ran):
            yield ("" if listing else "\n") + f"- {_call_line(block)}\n"
            listing = True
            continue
        listing = False
        match block:
            case Boundary():
                yield f"\n---\n\n*Compacted ({block.trigger}): "
                yield f"{block.pre_tokens:,} → {block.post_tokens:,} tokens*\n"
            case Said():
                yield f"\n## {display.speaker(block.role)}\n\n{block.text}\n"
            case Ran() if tools:
                yield f"\n### {block.tool}\n\n```json\n{_json(block.input)}\n```\n"
                yield f"\n```\n{block.output}\n```\n"
            case _:
                pass


def _call_line(ran: Ran) -> str:
    given = [ran.input.get(k) for k in CALL_INPUTS] + list(ran.input.values())
    what = next((v for v in given if isinstance(v, str) and v.strip()), "")
    line = f"{ran.tool}: {' '.join(what.split())}" if what else ran.tool
    return line if len(line) <= CALL_WIDTH - 2 else line[: CALL_WIDTH - 3] + "…"


def _json(value: Any) -> str:
    return orjson.dumps(value, option=orjson.OPT_INDENT_2).decode()


def _lsof_presence(presence: Path) -> str:
    try:
        result = subprocess.run(
            ["lsof", "-F", "pn", "+D", str(presence)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    return result.stdout


def _presence_pids(lsof_output: str, presence: Path) -> dict[str, int]:
    pids: dict[str, int] = {}
    current_pid: int | None = None
    for line in lsof_output.splitlines():
        if line.startswith("p"):
            with suppress(ValueError):
                current_pid = int(line[1:])
        elif line.startswith("n") and current_pid is not None:
            p = Path(line[1:])
            if p.parent == presence and p.suffix == ".lock":
                pids[p.stem] = current_pid
    return pids
