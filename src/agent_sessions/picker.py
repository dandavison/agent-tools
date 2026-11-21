"""Pickers over sessions in fzf: searching them, and the ones most recently active.

`search`: fzf reruns the search on every keystroke, through fzfui's live mode. A
row is a turn, so one session can appear several times; enter resumes the
session, and alt-enter resumes at the turn instead, which forks.

`latest`: the sessions most recently active, read from the transcripts by the
same code as the web page, one row per session, filtered by fzf as usual.

Both have the same account toggles, the same columns for a session, and the
same keys for reading a session and copying its id. fzf calls back into this
module for the rows, so it is runnable, with the picker's name as its first
argument. Filters given on the command line reach those callbacks through an
environment variable, and what the toggles control is fzfui's state.
"""

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import asdict, replace

from fzfui import Config, Live

from agent_sessions import db, display, index, latest, query

SESSIONS = f"{shlex.quote(sys.executable)} -m agent_sessions.cli"

FILTERS = "AGENT_SESSIONS_PICKER"

ACCOUNTS = {"claude": "work", "claude-personal": "personal"}

# More than a terminal shows, so that typing to filter them finds something.
LATEST_LIMIT = 30
# Seconds between rereads of the transcripts, so the list keeps up with them.
LATEST_REFRESH = 5
# The prompt while writing a message to send.
SEND_PROMPT = "send> "

BOLD, DIM, GREEN, YELLOW, RESET = "\x1b[1m", "\x1b[2m", "\x1b[32m", "\x1b[33m", "\x1b[0m"

# Idle is waiting for me; busy is getting on without me.
STATUS = {"idle": YELLOW, "busy": GREEN}
# Reverse video, ended by turning off only that, so a match keeps the styling
# around it, such as mdcat's.
HIGHLIGHT, UNHIGHLIGHT = "\x1b[7m", "\x1b[27m"


def build(here: str | None, words: bool = False) -> Live:
    """The fzf app. `here` is the project run in, which alt-. limits the search to."""
    preview = f"{shlex.quote(sys.executable)} -m agent_sessions.picker preview {{1}} {{q}}"
    app = _new("search", preview)
    app.items(_items)
    # The mode line shows the project when limited to one, then p and w for
    # the accounts searched, then "words" when matching is by word.
    app.toggle(
        "scope",
        key="alt-." if here else None,
        values=["", here] if here else [""],
        label=lambda v: v,
        description="Every project / this project",
    )
    _account_toggles(app)
    app.toggle(
        "match",
        key="alt-m",
        values=["words", "substring"] if words else ["substring", "words"],
        label=lambda v: "words" if v == "words" else "",
        description="Substring / stemmed word matching",
    )
    app.bind("enter", f"become({SESSIONS} resume {{2}})", "Resume the session where it is now")
    app.bind("alt-enter", f"become({SESSIONS} resume {{1}})", "Resume at this turn (forks)")
    _session_keys(app, copied="ID@POINT")
    app.background(f"{SESSIONS} sync -q")
    return app


def preview_args(at: str, text: str) -> list[str]:
    """The `agent sessions cat` arguments that preview a search picker's row.

    A row is a turn, `ID@POINT`, shown with the match in view; with nothing
    typed the rows are recent sessions, `ID`, shown by their last turn.
    """
    if "@" in at:
        return ["cat", at, "--styled", "--highlight", text]
    return ["cat", at, "--styled", "--last"]


def latest_app() -> Live:
    """The fzf app over the sessions most recently active."""
    app = _new("latest", f"{SESSIONS} cat {{1}} --styled --last 2>/dev/null")
    app.filtering = True
    app.refresh_every = LATEST_REFRESH
    # A refresh reorders the rows; the cursor stays on the session it was on.
    app.config.fzf_options += ["--track", "--id-nth", "1"]
    app.items(lambda _, state: latest_rows(state, LATEST_LIMIT))
    _account_toggles(app)
    _send_mode(app)
    reload = app.reload_action()
    # Each says whether it happened, so its output is left on screen until a key.
    for key, verb, what in (
        ("alt-x", "close", "Quit the session, as C-d C-d would, if it is idle"),
        ("alt-t", "transfer", "Move the session to the other account"),
    ):
        app.bind(key, f"execute({SESSIONS} {verb} {{1}}; read -rsn1)+{reload}", what)
    app.bind("ctrl-r", reload, "Reread the transcripts")
    _session_keys(app, copied="ID")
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
    prompt. Enter and esc ask fzf which mode it is in by its prompt.
    """
    writing = f"[[ $FZF_PROMPT == {shlex.quote(SEND_PROMPT)} ]]"
    filtering = f"change-prompt({app.live_prompt})+enable-search+clear-query"
    sent = (
        f"execute({SESSIONS} send {{1}} {{q}} > /dev/null || read -rsn1)"
        f"+{filtering}+refresh-preview"
    )
    go = f"execute-silent({SESSIONS} resume {{1}})"
    app.bind(
        "alt-s",
        f"transform:[[ {{3}} == running ]] && echo {_deferred(go)}"
        f" || echo {shlex.quote(f'disable-search+change-prompt({SEND_PROMPT})+clear-query')}",
        "Write a message to start the session with; or go to it if it is running",
    )
    app.bind(
        "enter",
        f"transform:{writing} && echo {_deferred(sent)} || echo {_deferred(go)}",
        "Go to the session, or start it with the message written",
    )
    app.bind(
        "esc",
        f"transform:{writing} && echo {shlex.quote(filtering)} || echo abort",
        "Stop writing a message, or exit",
    )


def _deferred(action: str) -> str:
    """`action` for a transform command to echo, its placeholders left for fzf to fill.

    fzf fills placeholders into a transform command before running it, quoted
    for the shell, and those quotes would end the quoting of the echoed action:
    a message would be split into words. Escaped, they are filled when fzf runs
    the echoed action.
    """
    return shlex.quote(action).replace("{", "\\{")


# The latest picker's tmux window, found by a window option rather than its name.
WINDOW = "sessions"
MARK = "@agent-sessions"


def window(command: str | None = None, toggle: bool = True) -> None:
    """Switch to the latest picker's tmux window, opening it if need be.

    With `toggle`, from the picker's window it goes back to the last one.

    The picker keeps running in its window while you are elsewhere, so coming
    back finds it as it was left. `command` runs the picker in a new window, by
    default under an interactive shell so that the picker gets the environment
    a terminal would, FZF_DEFAULT_OPTS among it.
    """
    session = _tmux("display-message", "-p", "#{session_id}")
    windows = [
        line.split("\t")
        for line in _tmux(
            "list-windows", "-t", session, "-F", f"#{{window_id}}\t#{{{MARK}}}\t#{{window_active}}"
        ).splitlines()
    ]
    found = next(((id, active) for id, mark, active in windows if mark == "latest"), None)
    if found and found[1] == "1":
        if toggle:
            _tmux("last-window", "-t", session)
    elif found:
        _tmux("select-window", "-t", found[0])
    else:
        shell = os.environ.get("SHELL", "zsh")
        opened = _tmux(
            "new-window",
            "-P",
            "-F",
            "#{window_id}",
            "-t",
            session,
            "-n",
            WINDOW,
            command or f"{shell} -ic {shlex.quote(f'{SESSIONS} latest')}",
        )
        _tmux("set-option", "-w", "-t", opened, MARK, "latest")


def _tmux(*args: str) -> str:
    socket = os.environ.get("AGENT_SESSIONS_TMUX_SOCKET")
    done = subprocess.run(
        ["tmux", *(["-L", socket] if socket else []), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return done.stdout.strip()


def run_latest(agent: str | None) -> int:
    return latest_app().run("", _accounts_shown(agent))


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
    return build(here, words).run(initial_query, values)


def rows(
    conn: sqlite3.Connection,
    text: str,
    state: dict[str, str],
    fixed: query.Filters,
    limit: int,
    running: dict[str, str] | None = None,
) -> list[str]:
    """fzf's lines for a query: `ID@POINT`, `ID`, `running` or nothing, and what is shown.

    An empty query lists the most recent sessions, whose rows have no point.
    `running` is each running session's status by id, read from the agents if
    not given.
    """
    accounts = _accounts(state)
    if not accounts:
        return []
    filters = replace(
        fixed,
        project=state.get("scope") or fixed.project,
        agent=accounts[0] if len(accounts) == 1 else None,
    )
    status = _running(accounts) if running is None else running
    if not text.strip():
        return [
            _row(s, s["id"], status.get(s["id"], ""), "", [])
            for s in query.recent(conn, filters, "recent", limit)
        ]
    match = state.get("match", "substring")
    try:
        hits = query.hits(conn, text, filters, limit, match=match)
    except sqlite3.OperationalError:
        # A word query half typed, such as an unclosed quote.
        return []
    needles = highlighted(text)
    return [
        _row(
            h,
            f"{h['id']}@{h['point']}",
            status.get(h["id"], ""),
            display.snippet(h["snippet"], text),
            needles,
        )
        for h in hits
    ]


def latest_rows(state: dict[str, str], limit: int) -> list[str]:
    """fzf's lines for the latest sessions: `ID`, `ID` again, `running` or nothing, and what is
    shown."""
    accounts = _accounts(state)
    if not accounts:
        return []
    return [
        f"{f.session['id']}\t{f.session['id']}\t{'running' if f.running else ''}\t"
        + _columns(f.session, f.active_at, f.running)
        + f"  {' '.join(f.last.split())[:300]}"
        for f in latest.latest(accounts, limit)
    ]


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


def _new(name: str, preview: str) -> Live:
    return Live(
        callback=[sys.executable, "-m", "agent_sessions.picker", name],
        config=Config(
            delimiter="\t",
            preview_command=preview,
            preview_window="up,70%,wrap,border-bottom",
            fzf_options=["--with-nth", "4..", "--no-hscroll"],
        ),
        footer_separator=" ",
    )


def _account_toggles(app: Live) -> None:
    """alt-p and alt-w turn each account on and off, shown as p and w on the mode line."""
    for name, key, letter in (("personal", "alt-p", "p"), ("work", "alt-w", "w")):
        app.toggle(
            name,
            key=key,
            values=["on", "off"],
            label=lambda v, letter=letter: letter if v == "on" else "",
            description=f"Show the {name} account or not",
        )


def _accounts_shown(agent: str | None) -> dict[str, str]:
    """The account toggles' first values, for both accounts or the one asked for."""
    return {
        "personal": "off" if agent == "claude" else "on",
        "work": "off" if agent == "claude-personal" else "on",
    }


def _accounts(state: dict[str, str]) -> list[str]:
    """The agents whose account toggle is on."""
    return [
        agent
        for agent, toggle in (("claude-personal", "personal"), ("claude", "work"))
        if state.get(toggle, "on") == "on"
    ]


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


def _columns(s: dict, when: int | None, running: str) -> str:
    """A session's account, project, age, title and whether it is running, in columns.

    The same in every picker. A title wider than its column is cut with an
    ellipsis. Characters drawn two columns wide, such as emoji, push the
    columns after them out of line.
    """
    account = ACCOUNTS.get(s["agent"], s["agent"])[:4]
    title = s["title"] or ""
    title = title if len(title) <= TITLE else title[: TITLE - 1] + "…"
    status = f"● {running}" if running else ""
    return (
        f"{DIM}{account:<4} {(s['project'] or ''):<20.20} {display.ago(when):>8}{RESET}"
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


def _row(s: dict, at: str, running: str, snippet: str, needles: list[str]) -> str:
    shown = _columns(s, s["ended_at"], running)
    if snippet:
        shown += f"  {highlight(' '.join(snippet.split()), needles)}"
    return f"{at}\t{s['id']}\t{'running' if running else ''}\t{shown}"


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
    app = (
        latest_app()
        if name == "latest"
        else build(settings.get("here"), settings.get("words", False))
        if name == "search"
        else None
    )
    if app is None or not app.dispatch(callback):
        sys.exit(
            f"usage: {sys.argv[0]} is called back by fzf;"
            " run `agent sessions search` or `agent sessions latest`."
        )
