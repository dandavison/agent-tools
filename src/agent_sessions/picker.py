"""Searching sessions interactively: type, see the matching turns, resume one.

fzf reruns the search on every keystroke, through fzfui's live mode. A row is a
turn, so one session can appear several times; enter resumes the session, and
alt-enter resumes at the turn instead, which forks.

fzf calls back into this module for the rows, so it is runnable. Filters given
on the command line reach those callbacks through an environment variable, and
what the toggles control is fzfui's state.
"""

import json
import os
import re
import shlex
import sqlite3
import sys
from dataclasses import asdict, replace

from fzfui import Config, Live

from agent_sessions import db, display, query

SESSIONS = f"{shlex.quote(sys.executable)} -m agent_sessions.cli"

FILTERS = "AGENT_SESSIONS_PICKER"

ACCOUNTS = {"both": "work + personal", "claude": "work", "claude-personal": "personal"}

MATCHES = {"substring": "substring", "words": "words (stemmed)"}

BOLD, DIM, HIGHLIGHT, RESET = "\x1b[1m", "\x1b[2m", "\x1b[1;33m", "\x1b[0m"


def build(scopes: list[str], words: bool = False) -> Live:
    """The fzf app. `scopes` are the projects to cycle through, "" being all of them."""
    preview = (
        f"{SESSIONS} cat {{1}} --highlight {{q}} 2>/dev/null"
        f" || {SESSIONS} cat {{2}} --last 2>/dev/null"
    )
    app = Live(
        callback=[sys.executable, "-m", "agent_sessions.picker"],
        config=Config(
            delimiter="\t",
            preview_command=preview,
            preview_window="up,60%,wrap,border-bottom",
            fzf_options=["--with-nth", "3..", "--no-hscroll"],
        ),
    )
    app.items(_items)
    app.toggle(
        "scope",
        key="alt-p" if len(scopes) > 1 else None,
        values=scopes,
        label=_scope_label,
        description="This project / every project",
    )
    app.toggle(
        "accounts",
        key="alt-a",
        values=list(ACCOUNTS),
        label=lambda v: ACCOUNTS[v],
        description="Work and personal / work / personal",
    )
    app.toggle(
        "match",
        key="alt-w",
        values=["words", "substring"] if words else ["substring", "words"],
        label=lambda v: MATCHES[v],
        description="Substring / stemmed word matching",
    )
    app.bind("enter", f"become({SESSIONS} resume {{2}})", "Resume the session")
    app.bind("alt-enter", f"become({SESSIONS} resume {{1}})", "Resume at this turn (forks)")
    app.bind("alt-o", f"execute({SESSIONS} cat {{2}} | less -R)", "Read the whole session")
    app.bind(
        "alt-c",
        f"execute-silent({shlex.quote(sys.executable)} -c"
        f" 'import sys, fzfui; fzfui.copy_to_clipboard(sys.argv[1])' {{1}})",
        "Copy ID@POINT",
    )
    app.background(f"{SESSIONS} sync -q")
    return app


def run(
    initial_query: str,
    scopes: list[str],
    words: bool,
    agent: str | None,
    filters: query.Filters,
    limit: int,
) -> int:
    os.environ[FILTERS] = json.dumps(
        {"filters": asdict(filters), "limit": limit, "scopes": scopes, "words": words}
    )
    values = {"scope": scopes[0], "accounts": agent or "both"}
    return build(scopes, words).run(initial_query, values)


def rows(
    conn: sqlite3.Connection, text: str, state: dict[str, str], fixed: query.Filters, limit: int
) -> list[str]:
    """fzf's lines for a query: `ID@POINT`, `ID` and what is shown, tab-separated.

    An empty query lists the most recent sessions, whose rows have no point.
    """
    accounts = state.get("accounts", "both")
    filters = replace(
        fixed,
        project=state.get("scope") or fixed.project,
        agent=None if accounts == "both" else accounts,
    )
    if not text.strip():
        return [_row(s, s["id"], "", []) for s in query.recent(conn, filters, "recent", limit)]
    match = state.get("match", "substring")
    try:
        hits = query.hits(conn, text, filters, limit, match=match)
    except sqlite3.OperationalError:
        # A word query half typed, such as an unclosed quote.
        return []
    needles = highlighted(text)
    return [
        _row(h, f"{h['id']}@{h['point']}", display.snippet(h["snippet"], text), needles)
        for h in hits
    ]


def highlighted(text: str) -> list[str]:
    """What to mark in a match: the query's words and phrases, without FTS syntax."""
    return [
        n.rstrip("*")
        for n in query.needles(text)
        if n.upper() not in {"AND", "OR", "NOT", "NEAR"} and n.rstrip("*")
    ]


def highlight(text: str, needles: list[str], after: str = RESET) -> str:
    if not needles:
        return text
    pattern = re.compile("|".join(re.escape(n) for n in needles), re.IGNORECASE)
    return pattern.sub(lambda m: f"{HIGHLIGHT}{m.group(0)}{after}", text)


def _row(s: dict, at: str, snippet: str, needles: list[str]) -> str:
    account = ACCOUNTS.get(s["agent"], s["agent"])[:4]
    shown = (
        f"{DIM}{account:<4} {(s['project'] or ''):<20.20} {display.ago(s['ended_at']):>8}{RESET}"
        f"  {BOLD}{(s['title'] or '')[:50]}{RESET}"
    )
    if snippet:
        shown += f"  {highlight(' '.join(snippet.split()), needles)}"
    return f"{at}\t{s['id']}\t{shown}"


def _scope_label(value: str) -> str:
    return f"project: {value}" if value else "all projects"


def _items(text: str, state: dict[str, str]) -> list[str]:
    settings = json.loads(os.environ.get(FILTERS, "{}"))
    fixed = query.Filters(**settings.get("filters", {}))
    with db.connect() as conn:
        return rows(conn, text, state, fixed, settings.get("limit", 100))


if __name__ == "__main__":
    settings = json.loads(os.environ.get(FILTERS, "{}"))
    app = build(settings.get("scopes", [""]), settings.get("words", False))
    if not app.dispatch(sys.argv[1:]):
        sys.exit(f"usage: {sys.argv[0]} is called back by fzf; run `agent sessions search`.")
