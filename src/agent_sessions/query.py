"""Reading the index. Nothing here writes."""

import re
import sqlite3
import time
from dataclasses import dataclass

from agent_sessions import db
from agent_sessions.contexts import identity, shown, slack_channel

# Weeks are as long as anyone needs; months and years vary and would need a calendar.
UNITS = {"h": 3600, "d": 86400, "w": 604800}

SUFFIXES = {"k": 1_000, "m": 1_000_000}

COLUMNS = (
    "id, project, agent, title, model, started_at, ended_at,"
    " n_user_turns, n_messages, context_tokens, output_tokens, dropped_tokens, cwd, git_branch"
)

# What each sort orders by, and which way round it reads best: newest, largest
# and longest first, but a name A to Z.
SORTS = {
    "recent": "ended_at",
    "project": "project",
    "context": "context_tokens",
    "turns": "n_user_turns",
    "title": "title",
}

ASCENDING = frozenset({"project", "title"})


def order_by(sort: str, reverse: bool = False) -> str:
    """Sessions missing the value sort last either way: they are not the answer."""
    column = SORTS[sort]
    descending = (sort not in ASCENDING) != reverse
    return f"{column} IS NULL, {column} {'DESC' if descending else 'ASC'}"


@dataclass(frozen=True, slots=True)
class Filters:
    project: str | None = None
    agent: str | None = None
    since: str | None = None
    min_context: str | None = None
    source: str | None = None
    any_source: bool = False

    def where(self) -> tuple[str, list[object]]:
        clauses, values = [], []
        if self.project:
            projects = [_project(p) for p in self.project.split()]
            clauses.append(f"({' OR '.join(c for c, _ in projects)})")
            values += [v for _, vs in projects for v in vs]
        if self.source:
            used = [_used(s) for s in self.source.split()]
            clauses.append(f"({(' OR ' if self.any_source else ' AND ').join(c for c, _ in used)})")
            values += [v for _, v in used]
        if self.agent:
            clauses.append("session.agent = ?")
            values.append(self.agent)
        if self.since:
            clauses.append("session.ended_at >= ?")
            values.append(int(time.time()) - parse_duration(self.since))
        if self.min_context:
            clauses.append("session.context_tokens >= ?")
            values.append(parse_count(self.min_context))
        return (" AND ".join(clauses) or "1", values)


def _used(source: str) -> tuple[str, object]:
    """A source a session's context included, or `recipe:<name>`, the recipe that built it."""
    recipe = source.removeprefix("recipe:")
    column, value = ("recipe", recipe) if recipe != source else ("identity", identity(source))
    return (
        f"EXISTS (SELECT 1 FROM context_source c WHERE c.session_id = session.id"
        f" AND c.{column} = ?)",
        value,
    )


def sources_used(conn: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """Every source a session was given, and every recipe as `recipe:<name>`, with any label.

    Not a Slack thread in a channel whose name is not known: its url means nothing.
    """
    channels = db.slack_channels(conn)
    rows = conn.execute(
        "SELECT identity FROM context_source UNION"
        " SELECT 'recipe:' || recipe FROM context_source WHERE recipe IS NOT NULL ORDER BY 1"
    )
    return [
        (uri, shown(uri, channels))
        for (uri,) in rows
        if not (channel := slack_channel(uri)) or channels.get(channel)
    ]


def _project(pattern: str) -> tuple[str, list[object]]:
    """A glob, or a name, which takes in its tasks.

    `-p temporal` should find its tasks too, since a closed one attributes to
    the bare repo while a live one keeps its branch.
    """
    if any(c in pattern for c in "*?["):
        return "session.project GLOB ?", [pattern]
    return "(session.project = ? OR session.project LIKE ?)", [pattern, f"{pattern}:%"]


def parse_duration(text: str) -> int:
    """`2w`, `36h`, `10d`."""
    if len(text) < 2 or text[-1] not in UNITS or not text[:-1].isdigit():
        raise ValueError(f"bad duration {text!r}: expected a number then one of h, d, w (e.g. 2w)")
    return int(text[:-1]) * UNITS[text[-1]]


def parse_count(text: str) -> int:
    """`500k`, `1m`, `20000`."""
    scale = SUFFIXES.get(text[-1:].lower(), 1)
    digits = text[:-1] if scale > 1 else text
    if not digits.isdigit():
        raise ValueError(f"bad count {text!r}: expected a number, optionally suffixed k or m")
    return int(digits) * scale


def recent(
    conn: sqlite3.Connection,
    filters: Filters,
    sort: str,
    limit: int,
    reverse: bool = False,
    offset: int = 0,
) -> list[dict]:
    where, values = filters.where()
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM session WHERE {where}"
        f" ORDER BY {order_by(sort, reverse)} LIMIT ? OFFSET ?",
        [*values, limit, offset],
    )
    return [dict(row) for row in rows]


MATCHES = ("substring", "words")

# What was said, by me or the agent. Tool calls are not indexed at all, and an
# attachment is what a hook or a file put into the context, not what anyone said.
SAID = "node.role IN ('user', 'assistant', 'summary') AND node.text != ''"


def search(
    conn: sqlite3.Connection,
    text: str,
    filters: Filters,
    limit: int,
    offset: int = 0,
    match: str = "substring",
) -> list[dict]:
    """Sessions with a message matching `text`, best match first, each with its best message."""
    return _found(conn, text, filters, limit, offset, match, per_turn=False)


def hits(
    conn: sqlite3.Connection,
    text: str,
    filters: Filters,
    limit: int,
    offset: int = 0,
    match: str = "substring",
) -> list[dict]:
    """Turns with a message matching `text`, best match first, each with its best message.

    A row is a session row plus `turn`, the uuid of what I said to start the
    turn, and `point`, `role` and `snippet` for the message that matched. A fork
    is written as a copy of its parent's records, uuids and all, so a turn the
    two share is found once, in whichever session was active more recently.
    """
    return _found(conn, text, filters, limit, offset, match, per_turn=True)


def _found(
    conn: sqlite3.Connection,
    text: str,
    filters: Filters,
    limit: int,
    offset: int,
    match: str,
    per_turn: bool,
) -> list[dict]:
    """The one query behind both views of a search, which differ only in what a row is.

    `substring`: every word, or "quoted phrase", occurs in one message,
    ignoring case; most recent match first. This is what makes sense while a
    query is still being typed. SQLite's lower() only folds ASCII, so case is
    not ignored in other scripts.

    `words`: SQLite FTS5, stemmed, with phrases and operators. Ranking blends
    BM25 with recency: what I am looking for is nearly always something recent,
    and a five-month-old exact match is rarely the one.
    """
    where, values = filters.where()
    if match == "words":
        if not text.strip():
            return []
        # bm25() may only be called where the fts table is queried directly,
        # so ranking and picking the best message are separate steps.
        source = "node_fts JOIN node ON node.rowid = node_fts.rowid"
        matching, needles = "node_fts MATCH ?", [as_match(text)]
        rank = f"bm25(node_fts) * (1 + {_RECENCY})"
    else:
        needles = _needles(text)
        if not needles:
            return []
        source = "node"
        matching = " AND ".join("instr(lower(node.text), ?) > 0" for _ in needles)
        rank = "-COALESCE(node.ts, 0)"
    partition = "COALESCE(turn, point)" if per_turn else "sid"
    rows = conn.execute(
        f"""
        WITH matched AS (
            SELECT node.session_id AS sid, node.uuid AS point, node.role AS role,
                   node.text AS snippet, {rank} AS rank, session.ended_at AS active,
                   (SELECT t.uuid FROM node t
                     WHERE t.session_id = node.session_id AND t.seq <= node.seq
                       AND t.role IN ('user', 'summary') AND t.text != ''
                     ORDER BY t.seq DESC LIMIT 1) AS turn
            FROM {source}
            JOIN session ON session.id = node.session_id
            WHERE {matching} AND {SAID} AND {where}
        ),
        best AS (
            SELECT *, row_number() OVER (
                PARTITION BY {partition} ORDER BY rank, active DESC
            ) AS n
            FROM matched
        )
        SELECT {COLUMNS}, best.turn, best.point, best.role, best.snippet, best.rank
        FROM best
        JOIN session ON session.id = best.sid
        WHERE best.n = 1
        ORDER BY best.rank
        LIMIT ? OFFSET ?
        """,
        [*needles, *values, limit, offset],
    )
    return [dict(row) for row in rows]


def _needles(text: str) -> list[str]:
    """Words and "quoted phrases", each to be found as it is, ignoring case."""
    return [needle.lower() for quoted, bare in _NEEDLES.findall(text) if (needle := quoted or bare)]


_NEEDLES = re.compile(r'"([^"]*)"?|(\S+)')


def as_match(text: str) -> str:
    """User text as an FTS5 query: a URL or a path is a term, not syntax.

    FTS5 reads `https://…` as a column filter and rejects it, and the string
    most worth searching for is often one of those. So anything FTS5 would not
    take as a bareword becomes a quoted phrase, which matches its words in
    order. Phrases, prefixes, operators and grouping still mean what they say.
    """
    return " ".join(
        term if _is_syntax(term) else '"{}"'.format(term.replace('"', ""))
        for term in _TERMS.findall(text)
    )


def _is_syntax(term: str) -> bool:
    return term.startswith('"') or term in _OPERATORS or _BAREWORD.fullmatch(term) is not None


_TERMS = re.compile(r'"[^"]*"?|[()]|[^\s()]+')
_OPERATORS = frozenset({"AND", "OR", "NOT", "NEAR", "(", ")"})
_BAREWORD = re.compile(r"\w+\*?")


# bm25 is negative and lower is better, so the boost multiplies: a recent hit
# becomes more negative and sorts first. The boost decays over months, halving
# at about 30 days old.
_RECENCY = "3.0 / (1.0 + (strftime('%s', 'now') - COALESCE(session.ended_at, 0)) / 2592000.0)"


def worked_in(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """The projects worked in and the tasks of them, as wormhole names both.

    A project is the part before the colon and a task is the whole key. Filtering
    by a project takes in its tasks; filtering by a task is one of them. The
    filter offers both, so both are counted here.
    """
    keys = {
        row["project"]
        for row in conn.execute("SELECT DISTINCT project FROM session WHERE project != ''")
        if row["project"]
    }
    return sorted({k.split(":")[0] for k in keys}), sorted(k for k in keys if ":" in k)


def get(conn: sqlite3.Connection, id: str) -> dict | None:
    """Resolve a session by full id, bare native id, title, or unambiguous prefix.

    The title because that is the handle the agent hands out: Claude prints
    `claude --resume "<title>"` when a session is left, and it is what I am
    holding when I come here. Exactly, not by prefix — a title is prose, and
    half of one matching is a coincidence rather than a reference.
    """
    rows = conn.execute(
        f"SELECT {COLUMNS}, native_id, leaf_uuid, path FROM session"
        " WHERE id = ? OR native_id = ? OR title = ? OR id LIKE ? OR native_id LIKE ?"
        " LIMIT 2",
        (id, id, id, f"{id}%", f"{id}%"),
    ).fetchall()
    if len(rows) != 1:
        return None
    return dict(rows[0])


def by_ids(conn: sqlite3.Connection, ids: set[str]) -> dict[str, dict]:
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM session WHERE id IN ({','.join('?' * len(ids))})", list(ids)
    )
    return {row["id"]: dict(row) for row in rows}


def split_point(id: str) -> tuple[str, str]:
    """`<session>@<point>`: which session, and where in it to pick up."""
    session, _, at = id.partition("@")
    return session, at


def node(conn: sqlite3.Connection, session_id: str, at: str) -> dict | None:
    """Resolve a point in a session by uuid or any unambiguous prefix."""
    rows = conn.execute(
        "SELECT uuid, role, text, ts FROM node WHERE session_id = ? AND uuid LIKE ? LIMIT 2",
        (session_id, f"{at}%"),
    ).fetchall()
    if len(rows) != 1:
        return None
    return dict(rows[0])


def session_of(conn: sqlite3.Connection, at: str) -> str | None:
    """The session a point belongs to, for when one is handed over on its own.

    A point is only addressable inside a session, so an id that turns out to be
    one is a mistake with an answer rather than a session that is not there.
    """
    rows = conn.execute(
        "SELECT DISTINCT session_id FROM node WHERE uuid LIKE ? LIMIT 2", (f"{at}%",)
    ).fetchall()
    return str(rows[0]["session_id"]) if len(rows) == 1 else None


def turns(conn: sqlite3.Connection, session_id: str) -> list[dict]:
    """What I said, in order, with how large the context had grown by then.

    A user record carries no usage of its own — only the model's replies do —
    so each turn borrows the context of the next reply, which is the first one
    to have counted what I just said.
    """
    rows = conn.execute(
        """
        SELECT uuid, seq, role, ts, text, is_branch_point,
               (SELECT reply.context_tokens FROM node reply
                 WHERE reply.session_id = node.session_id
                   AND reply.seq >= node.seq
                   AND reply.context_tokens > 0
                 ORDER BY reply.seq LIMIT 1) AS context_tokens
        FROM node
        WHERE session_id = ? AND text != '' AND role IN ('user', 'summary')
        ORDER BY seq
        """,
        (session_id,),
    )
    return [dict(row) for row in rows]


def forks(conn: sqlite3.Connection, session_id: str) -> list[dict]:
    """Sessions branched off this one, each with the turn it left from.

    A fork records the uuid of the message it was spliced at, which is rarely a
    turn of its own; the turn it belongs to is the last one at or before it. A
    fork of a session that is not indexed has nothing to hang on, and gets no
    turn.
    """
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT child, at_uuid, session.title FROM session_edge"
            " LEFT JOIN session ON session.id = child"
            " WHERE parent = ? AND kind = 'fork'",
            (session_id,),
        )
    ]
    if not rows:
        return []
    seq = {
        r["uuid"]: r["seq"]
        for r in conn.execute("SELECT uuid, seq FROM node WHERE session_id = ?", (session_id,))
    }
    starts = sorted((t["seq"], t["uuid"]) for t in turns(conn, session_id))
    for row in rows:
        row["turn"] = _turn_holding(starts, seq.get(row["at_uuid"] or ""))
    return rows


def _turn_holding(starts: list[tuple[int, str]], at: int | None) -> str | None:
    if at is None:
        return None
    return next((uuid for seq, uuid in reversed(starts) if seq <= at), None)


def forked_from(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """The session this one was branched off, if it is indexed."""
    rows = conn.execute(
        "SELECT parent, at_uuid, session.title FROM session_edge"
        " LEFT JOIN session ON session.id = parent"
        " WHERE child = ? AND kind = 'fork'",
        (session_id,),
    ).fetchall()
    return dict(rows[0]) if rows else None
