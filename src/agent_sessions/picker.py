"""The picker over sessions in fzf: the ones most recently active, and a search of all of them.

It lists the sessions most recently active, read from the transcripts by the
same code as the web page, one row per session, filtered by fzf as usual.
ctrl-s switches to searching, through fzfui's live mode: fzf reruns the search
on every keystroke, and a row is a matching turn, so one session can appear
several times. esc goes back to the list. `agent sessions latest` starts it
listing and `agent sessions search` starts it searching.

Every row has the same fields, so the keys work on either: enter goes to the
session, and alt-enter resumes at a matching turn, which forks. fzf calls back
into this module for the rows, so it is runnable, with `app` as its first
argument. Filters given on the command line reach those callbacks through an
environment variable, and what the toggles control is fzfui's state.
"""

import json
import os
import re
import shlex
import sqlite3
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import fzfui
from fzfui import Config, Live

from agent_sessions import colors, db, display, index, latest, query, resume
from agent_sessions.models import Running

SESSIONS = f"{shlex.quote(sys.executable)} -m agent_sessions.cli"

FILTERS = "AGENT_SESSIONS_PICKER"

# Each account as a row shows it: the letter its toggle shows on the mode line.
ACCOUNTS = {"claude": "w", "claude-personal": "p"}

# More than a terminal shows, so that typing to filter them finds something.
LATEST_LIMIT = 30
# The prompt while writing a message to send.
SEND_PROMPT = "send> "

BOLD, DIM, GREEN, YELLOW, RESET = "\x1b[1m", "\x1b[2m", "\x1b[32m", "\x1b[33m", "\x1b[0m"

# Idle is waiting for me; busy is getting on without me.
STATUS = {"idle": YELLOW, "busy": GREEN}
# Reverse video, ended by turning off only that, so a match keeps the styling
# around it, such as mdcat's.
HIGHLIGHT, UNHIGHLIGHT = "\x1b[7m", "\x1b[27m"


def preview_args(at: str, text: str) -> list[str]:
    """The `agent sessions cat` arguments that preview a search result's row.

    A row is a turn, `ID@POINT`, shown with the match in view; with nothing
    typed the rows are recent sessions, `ID`, shown by their last turn.
    """
    if "@" in at:
        return ["cat", at, "--styled", "--highlight", text]
    return ["cat", at, "--styled", "--last"]


def app(here: str | None, words: bool = False, callback: list[str] | None = None) -> Live:
    """The fzf app: the latest sessions, filtered by fzf; on ctrl-s, a search of all that was said.

    `here` is the project run in, which alt-. limits the search to; `words`
    starts the search matching by word. `callback` is what fzf runs to call
    back into the app, this module by default; bindings are built with it.
    """
    app = _new(f"{SESSIONS} cat {{1}} --styled --last --calls 2>/dev/null")
    if callback:
        app.callback = callback
    app.filtering = True
    # The picker runs for days in its own window, and its fzf keeps the
    # bindings it started with while its callbacks run the code as it is now.
    app.restart_when_changed = [Path(__file__).parent, Path(fzfui.__file__).parent]
    app.items(lambda _, state: latest_rows(state, LATEST_LIMIT))
    app.search(_items)
    app.search_preview = (
        f"{shlex.quote(sys.executable)} -m agent_sessions.picker preview {{1}} {{q}}"
    )
    # The mode line shows the project when the search is limited to one, then p
    # and w for the accounts shown, then "words" when the search matches by
    # word, then "others" when sessions not running are listed too.
    app.toggle(
        "scope",
        key="alt-." if here else None,
        values=["", here] if here else [""],
        label=lambda v: v,
        description="Search every project / this project",
    )
    _account_toggles(app)
    app.toggle(
        "match",
        key="alt-m",
        values=["words", "substring"] if words else ["substring", "words"],
        label=lambda v: "words" if v == "words" else "",
        description="Search by substring / stemmed word",
    )
    app.toggle(
        "others",
        key="alt-,",
        values=["hidden", "shown"],
        label=lambda v: "others" if v == "shown" else "",
        description="List sessions that are not running too, or not",
    )
    _send_mode(app)
    reload = app.reload_action()
    # Each says whether it happened, so its output is left on screen until a key.
    for key, verb, what in (
        ("alt-x", "close", "Quit the session, as C-d C-d would, if it is idle"),
        ("alt-t", "transfer", "Move the session to the other account"),
    ):
        app.bind(key, f"execute({SESSIONS} {verb} {{2}}; read -rsn1)+{reload}", what)
    app.bind(
        "alt-enter",
        f"execute({SESSIONS} resume {{1}} || read -rsn1)",
        "Resume at the matching turn, which forks",
    )
    app.bind("ctrl-r", reload, "Reread the transcripts, or search again")
    _session_keys(app, copied="ID, or ID@POINT for a match")
    # Once, so that resuming a session started since the last sync finds it.
    # Previews read transcripts that are not indexed yet without syncing.
    app.background(f"{SESSIONS} sync -q")
    return app


def _send_mode(app: Live) -> None:
    """Enter goes to the selected session, leaving the picker running; alt-s writes it a message.

    A running session cannot be sent a message from outside it, so alt-s on one
    goes to it instead, to type there. For one that is not running, alt-s makes
    the input line the message: the list stops being filtered so the selection
    stays put, and Enter starts the session with the message as its first
    prompt. Writing a message is for the list, not the search, whose input line
    is the search. Enter and esc ask fzf which mode it is in by its prompt; esc
    while searching goes back to the list.
    """
    writing = f"[[ $FZF_PROMPT == {shlex.quote(SEND_PROMPT)} ]]"
    searching = f"[[ $FZF_PROMPT == {shlex.quote(app.search_prompt)} ]]"
    filtering = f"change-prompt({app.live_prompt})+enable-search+clear-query"
    sent = (
        f"execute({SESSIONS} send {{2}} {{q}} > /dev/null || read -rsn1)"
        f"+{filtering}+refresh-preview"
    )
    # Going is the row's own wormhole request where it has one, sent without
    # starting Python; else resume, which says why the session cannot be had.
    go = (
        f"elif [[ -n {{4}} ]]; then echo {_deferred('execute-silent(curl -sf -X POST {4})')};"
        f" else echo {_deferred(f'execute({SESSIONS} resume {{2}} || read -rsn1)')}; fi"
    )
    app.bind(
        "alt-s",
        f"transform:if {searching}; then echo ignore;"
        f" elif [[ {{3}} != running ]]; then"
        f" echo {shlex.quote(f'disable-search+change-prompt({SEND_PROMPT})+clear-query')}; {go}",
        "Write a message to start the session with; or go to it if it is running",
    )
    app.bind(
        "enter",
        f"transform:if {writing}; then echo {_deferred(sent)}; {go}",
        "Go to the session, or start it with the message written",
    )
    switch = " ".join(shlex.quote(part) for part in app.callback) + " _switch"
    app.bind(
        "esc",
        f"transform:if {writing}; then echo {shlex.quote(filtering)};"
        f" elif {searching}; then {switch}; else echo abort; fi",
        "Stop writing a message, go back from the search to the list, or exit",
    )


def _deferred(action: str) -> str:
    """`action` for a transform command to echo, its placeholders left for fzf to fill.

    fzf fills placeholders into a transform command before running it, quoted
    for the shell, and those quotes would end the quoting of the echoed action:
    a message would be split into words. Escaped, they are filled when fzf runs
    the echoed action.
    """
    return shlex.quote(action).replace("{", "\\{")


def run_latest(agent: str | None) -> int:
    """The picker, listing the latest sessions."""
    return app(here=None).run("", _accounts_shown(agent))


def run(
    initial_query: str,
    here: str | None,
    here_only: bool,
    words: bool,
    agent: str | None,
    filters: query.Filters,
    limit: int,
) -> int:
    os.environ[FILTERS] = json.dumps(
        {"filters": asdict(filters), "limit": limit, "here": here, "words": words}
    )
    values = {"scope": here if here and here_only else ""} | _accounts_shown(agent)
    return app(here, words).run(initial_query, values, searching=True)


def rows(
    conn: sqlite3.Connection,
    text: str,
    state: dict[str, str],
    fixed: query.Filters,
    limit: int,
    running: dict[str, str] | None = None,
) -> list[str]:
    """fzf's lines for a query: `ID@POINT`, `ID`, `running` or nothing, nothing, and what is shown.

    An empty query lists the most recent sessions, whose rows have no point.
    `running` is each running session's status by id, read from the agents if
    not given.
    """
    accounts = _accounts(state)
    filters = replace(
        fixed,
        project=state.get("scope") or fixed.project,
        agent=accounts[0] if len(accounts) == 1 else None,
    )
    status = _running(accounts) if running is None else running
    if not text.strip():
        recent = query.recent(conn, filters, "recent", limit)
        color = colors.known([s["project"] or "" for s in recent])
        return [_row(s, s["id"], status.get(s["id"], ""), "", [], color) for s in recent]
    match = state.get("match", "substring")
    try:
        hits = query.hits(conn, text, filters, limit, match=match)
    except sqlite3.OperationalError:
        # A word query half typed, such as an unclosed quote.
        return []
    needles = highlighted(text)
    color = colors.known([h["project"] or "" for h in hits])
    return [
        _row(
            h,
            f"{h['id']}@{h['point']}",
            status.get(h["id"], ""),
            display.snippet(h["snippet"], text),
            needles,
            color,
        )
        for h in hits
    ]


def latest_rows(state: dict[str, str], limit: int) -> list[str]:
    """fzf's lines for the latest sessions: `ID`, `ID` again, `running` or nothing, the wormhole
    request that goes to the session, and what is shown."""
    accounts = _accounts(state)
    found = latest.latest(accounts, limit, running_only=state.get("others") != "shown")
    color = colors.assign([f.session["project"] or "" for f in found], int(time.time()))
    return [
        f"{f.session['id']}\t{f.session['id']}\t{'running' if f.running else ''}\t{_going(f)}\t"
        + _columns(f.session, f.active_at, f.running, color[f.session["project"] or ""])
        + f"  {' '.join(f.last.split())[:300]}"
        for f in found
    ]


def _going(found: latest.Latest) -> str:
    """The wormhole request that takes me to the session, or nothing if it cannot be resumed."""
    running = Running(pid=found.pid, status=found.running) if found.pid else None
    try:
        return resume.url(found.session, running)
    except resume.NotResumable:
        return ""


def highlighted(text: str) -> list[str]:
    """What to mark in a match: the query's words and phrases, without FTS syntax."""
    return [
        n.rstrip("*")
        for n in query.needles(text)
        if n.upper() not in {"AND", "OR", "NOT", "NEAR"} and n.rstrip("*")
    ]


def highlight(text: str, needles: list[str]) -> str:
    if not needles:
        return text
    pattern = re.compile("|".join(re.escape(n) for n in needles), re.IGNORECASE)
    return pattern.sub(lambda m: f"{HIGHLIGHT}{m.group(0)}{UNHIGHLIGHT}", text)


def _new(preview: str) -> Live:
    """A picker whose rows show from field 5 on; the fields before it are for keys."""
    return Live(
        callback=[sys.executable, "-m", "agent_sessions.picker", "app"],
        config=Config(
            delimiter="\t",
            preview_command=preview,
            preview_window="up,70%,wrap,border-bottom",
            fzf_options=["--with-nth", "5..", "--no-hscroll"],
        ),
        footer_separator=" ",
    )


# The accounts each choice shows, as their agents, and as the mode line shows them.
ACCOUNT_CHOICES = {
    "both": (["claude-personal", "claude"], "p w"),
    "personal": (["claude-personal"], "p"),
    "work": (["claude"], "w"),
}


def _account_toggles(app: Live) -> None:
    """alt-p and alt-w show only the personal or work account, alt-a both."""
    app.toggle(
        "accounts",
        values=list(ACCOUNT_CHOICES),
        label=lambda v: ACCOUNT_CHOICES[v][1],
        keys={
            "alt-p": ("personal", "Only the personal account"),
            "alt-w": ("work", "Only the work account"),
            "alt-a": ("both", "Both accounts"),
        },
    )


def _accounts_shown(agent: str | None) -> dict[str, str]:
    """The accounts to start with: both, or the one asked for."""
    chosen = {"claude": "work", "claude-personal": "personal"}.get(agent or "", "both")
    return {"accounts": chosen}


def _accounts(state: dict[str, str]) -> list[str]:
    """The agents of the accounts chosen."""
    return ACCOUNT_CHOICES[state.get("accounts", "both")][0]


def _session_keys(app: Live, copied: str) -> None:
    """Reading the row's session, and copying field 1, which is `copied`."""
    app.bind("alt-o", f"execute({SESSIONS} cat {{2}} --styled | less -R)", "Read the whole session")
    app.bind(
        "alt-c",
        f"execute-silent({shlex.quote(sys.executable)} -c"
        f" 'import sys, fzfui; fzfui.copy_to_clipboard(sys.argv[1])' {{1}})",
        f"Copy {copied}",
    )


# The widths of the title and status columns, so what follows them lines up.
TITLE, STATUS_WIDTH = 40, len("● busy")


def _columns(s: dict, when: int | None, running: str, color: str) -> str:
    """A session's account, project, age, title and whether it is running, in columns.

    The project is shown in `color`, which is the project's from `colors`.

    The same in every picker. A title wider than its column is cut with an
    ellipsis. Characters drawn two columns wide, such as emoji, push the
    columns after them out of line.
    """
    account = ACCOUNTS.get(s["agent"], "?")
    title = s["title"] or ""
    title = title if len(title) <= TITLE else title[: TITLE - 1] + "…"
    status = f"● {running}" if running else ""
    return (
        f"{DIM}{account}{RESET} {color}{(s['project'] or ''):<20.20}{RESET}"
        f" {DIM}{display.ago(when):>8}{RESET}"
        f"  {BOLD}{title:<{TITLE}}{RESET}"
        f"  {STATUS.get(running, '')}{status:<{STATUS_WIDTH}}{RESET}"
    )


def _running(agents: list[str]) -> dict[str, str]:
    """Each running session's status, by id."""
    return {
        f"{agent}:{native}": r.status
        for agent in agents
        for native, r in index.SOURCES[agent].live().items()
    }


def _row(
    s: dict, at: str, running: str, snippet: str, needles: list[str], color: dict[str, str]
) -> str:
    shown = _columns(s, s["ended_at"], running, color[s["project"] or ""])
    if snippet:
        shown += f"  {highlight(' '.join(snippet.split()), needles)}"
    # No wormhole request: enter resumes, which goes to a running session's pane.
    return f"{at}\t{s['id']}\t{'running' if running else ''}\t\t{shown}"


def _items(text: str, state: dict[str, str]) -> list[str]:
    settings = json.loads(os.environ.get(FILTERS, "{}"))
    fixed = query.Filters(**settings.get("filters", {}))
    with db.connect() as conn:
        return rows(conn, text, state, fixed, settings.get("limit", 100))


if __name__ == "__main__":
    settings = json.loads(os.environ.get(FILTERS, "{}"))
    name, *callback = sys.argv[1:] or [""]
    if name == "preview":
        from agent_sessions import cli

        at, text = (callback + ["", ""])[:2]
        sys.exit(cli.run(preview_args(at, text)))
    picker = app(settings.get("here"), settings.get("words", False)) if name == "app" else None
    if picker is None or not picker.dispatch(callback):
        sys.exit(
            f"usage: {sys.argv[0]} is called back by fzf;"
            " run `agent sessions search` or `agent sessions latest`."
        )
