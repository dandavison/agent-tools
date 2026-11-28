"""The agent sessions command line."""

import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from threading import Thread
from typing import Any, cast

import click
import segno

from agent_sessions import (
    agents,
    attend,
    attending,
    channel,
    contexts,
    db,
    display,
    index,
    latest,
    limits,
    log,
    models,
    operations,
    picker,
    query,
    reload,
    relocate,
    render,
    skill,
    topology,
    web,
    wormhole,
)
from agent_sessions.agents import NotInstalled
from agent_sessions.forget import forget as forget_session
from agent_sessions.models import Block, Said
from agent_sessions.render import Format, Renderer
from agent_sessions.resume import resume as resume_session
from agent_sessions.wormhole import WormholeUnavailable

EXIT_NO_RESULTS = 1
EXIT_USAGE = 2


class NoResults(Exception):
    """Nothing matched. Not an error, but worth its own exit code."""


def format_option(f):
    return click.option(
        "--format",
        "fmt",
        type=click.Choice([f.value for f in Format]),
        default=None,
        help="Output format. Defaults to agent when a coding agent or a pipe is detected.",
    )(
        click.option("--json", "as_json", is_flag=True, help="Shorthand for --format json.")(
            click.option(
                "-q", "--quiet", is_flag=True, help="Shorthand for --format quiet: ids only."
            )(f)
        )
    )


def renderer(fmt: str | None, as_json: bool, quiet: bool) -> Renderer:
    if sum(map(bool, (fmt, as_json, quiet))) > 1:
        raise click.UsageError("--format, --json and -q are mutually exclusive.")
    if as_json:
        return Renderer(Format.JSON)
    if quiet:
        return Renderer(Format.QUIET)
    return Renderer(Format(fmt) if fmt else render.detect())


class Main(click.Group):
    """Keeps the exit-code contract wherever it is mounted, e.g. as `agent sessions`."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except NoResults:
            ctx.exit(EXIT_NO_RESULTS)
        except (click.UsageError, ValueError) as e:
            message = e.format_message() if isinstance(e, click.UsageError) else str(e)
            print(f"Error: {message}", file=sys.stderr)
            ctx.exit(EXIT_USAGE)
        except click.exceptions.Abort:
            ctx.exit(EXIT_USAGE)
        except (NotInstalled, WormholeUnavailable) as e:
            print(f"Error: {e}", file=sys.stderr)
            ctx.exit(EXIT_USAGE)


@click.group(
    cls=Main,
    context_settings={"help_option_names": ["-h", "--help"]},
    epilog="""\b
Examples
  $ agent sessions sync
  $ agent sessions search "worktree relocation" -p wormhole
  $ agent sessions ls -p temporal --since 2w
  $ agent sessions latest --account personal
  $ agent sessions show claude:7e90a7c6 --turns
  $ agent sessions context claude:7e90a7c6
  $ agent sessions tree claude:7e90a7c6
  $ agent sessions cat claude:7e90a7c6 --tools
  $ agent sessions resume claude:7e90a7c6
  $ agent sessions resume claude:7e90a7c6@9f3c1d20
  $ agent sessions issue claude:7e90a7c6
  $ agent sessions attend
""",
)
@click.version_option()
def main() -> None:
    """Find and resume the sessions you have had with coding agents.

    `sync` brings the index up to date with the transcript files on disk; every
    other command reads.
    """


@main.command()
@click.option(
    "--agent",
    "agents",
    multiple=True,
    type=click.Choice(sorted(index.SOURCES)),
    help="Only read this agent's transcripts. Repeatable. Defaults to all.",
)
@format_option
def sync(agents: tuple[str, ...], fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Bring the index into line with the transcript files. Safe to re-run.

    The only command that writes. Reads every transcript, so it takes several
    seconds and there is nothing to keep incrementally correct. If a sync is
    already running this one does nothing, since that one will do the same.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    try:
        result = index.sync(conn, list(agents) or None, wait=False)
    except index.Busy:
        out.hint("A sync is already running; it will bring the index up to date.")
        return
    out.record(
        {
            "indexed": result.indexed,
            "nodes": result.nodes,
            "skipped": result.skipped,
            "duplicated": result.duplicated,
            "forgotten": result.forgotten,
        }
    )
    out.hint('Next: agent sessions search "<words>" | agent sessions ls -p <project> --since 2w')


@main.command()
@format_option
def status(fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Report index health: session counts, and whether a sync is due."""
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    total = conn.execute("SELECT count(*) FROM session").fetchone()[0]
    by_agent = conn.execute(
        "SELECT agent, count(*) AS n FROM session GROUP BY agent ORDER BY n DESC"
    ).fetchall()
    changed = index.stale(conn)
    out.record(
        {
            "db": str(db.DB_PATH),
            "sessions": total,
            **{row["agent"]: row["n"] for row in by_agent},
            "synced_at": display.ago(db.synced_at(conn)),
            "changed_since": changed,
        }
    )


def filter_options(f):
    for option in reversed(
        [
            click.option(
                "-p",
                "--project",
                help="Only these wormhole projects: space-separated globs; a name with no"
                " wildcard includes its tasks.",
            ),
            click.option(
                "--agent", type=click.Choice(sorted(index.SOURCES)), help="Only this agent."
            ),
            click.option("--since", help="Only agent-sessions touched within e.g. 36h, 10d, 2w."),
            click.option(
                "--min-context", help="Only agent-sessions whose context reached e.g. 500k."
            ),
            click.option(
                "--source",
                multiple=True,
                help="Only sessions whose context included this source, e.g. issue:413 (any"
                " part of the issue). Repeatable: all of them.",
            ),
            click.option("--recipe", help="Only sessions whose context this recipe built."),
            click.option(
                "--any-source", is_flag=True, help="Any of the sources and recipe, not all."
            ),
            click.option(
                "-n", "--limit", type=int, default=20, show_default=True, help="How many at most."
            ),
        ]
    ):
        f = option(f)
    return f


def filters(project, agent, since, min_context, source, recipe, any_source) -> query.Filters:
    used = [*source, *([f"recipe:{recipe}"] if recipe else [])]
    return query.Filters(
        project=project,
        agent=agent,
        since=since,
        min_context=min_context,
        source=" ".join(used) or None,
        any_source=any_source,
    )


@main.command(
    epilog="""\b
Examples
  $ agent sessions search                               # at a terminal: pick a turn
  $ agent sessions search compaction                    # any message containing it
  $ agent sessions search relocat worktree              # both, in one message, any order
  $ agent sessions search '"worktree relocation"'       # the exact phrase
  $ agent sessions search issues/379                    # punctuation is literal
  $ agent sessions search compaction --here             # only the project run in
  $ agent sessions search compaction --turns            # each matching turn, as ID@POINT
  $ agent sessions search compaction --words           # stemmed, whole words:
                                                  # matches Compaction, compacted
  $ agent sessions search 'nexus OR chasm' --words      # either
  $ agent sessions search compaction -p temporal --since 2w
  $ agent sessions search compaction -q | head -1       # bare id, to pipe
"""
)
@click.argument("query_text", metavar="[QUERY]", required=False)
@filter_options
@click.option("--here", is_flag=True, help="Only the project run in, with its tasks.")
@click.option("--turns", is_flag=True, help="One row per matching turn, not per session.")
@click.option("--words", is_flag=True, help="Stemmed word search, with phrases and OR / NOT.")
@format_option
def search(
    query_text,
    project,
    agent,
    since,
    min_context,
    source,
    recipe,
    any_source,
    limit,
    here,
    turns,
    words,
    fmt,
    as_json,
    quiet,
) -> None:
    """Find agent-sessions whose text matches QUERY. Best match first, one per line.

    Typed at a terminal, with no --json, -q or --format, it opens the picker of
    `agent sessions latest` instead, searching from QUERY: the matching turns
    update as you type, enter goes to the session and alt-enter resumes at the
    turn (which forks). alt-. limits the search to the project run in, alt-p
    shows only the personal account, alt-w only the work one and alt-a both,
    alt-m switches to word matching; the bottom line shows which are in force.
    alt-/ toggles between this search and the latest sessions; alt-h lists
    the keys.

    By default every word of QUERY, or "quoted phrase", must occur in one
    message, ignoring case, and the most recent match comes first. Punctuation
    is taken literally, so a URL or a path finds itself.

    `--words` uses SQLite full-text search instead: whole words, stemmed, so
    `relocate` finds "relocating", with "quoted phrases", OR and NOT, ranked by
    how well the text matches and how recent the session is. Stemming makes
    prefix search a trap there: "relocating" is stored as `reloc`, so `reloc*`
    matches it and `relocat*` does not.

    Every project and both accounts, unless `--here` limits it to the project
    run in, with its tasks, or `-p` names projects.

    Tool calls and their output are deliberately not indexed, so this searches
    what was said, not what was run. Use `agent sessions cat --tools` for those.
    """
    out = renderer(fmt, as_json, quiet)
    if not (fmt or as_json or quiet) and _at_terminal():
        cwd_project = wormhole.project_at(os.getcwd())
        default_limit = (
            click.get_current_context().get_parameter_source("limit")
            is click.core.ParameterSource.DEFAULT
        )
        code = picker.run(
            initial_query=query_text or "",
            here=cwd_project,
            here_only=here,
            words=words,
            agent=agent,
            filters=filters(project, None, since, min_context, source, recipe, any_source),
            limit=PICKER_LIMIT if default_limit else limit,
        )
        if code:
            sys.exit(code)
        return
    if not query_text:
        raise click.UsageError("give a QUERY.")
    if here and not project:
        project = wormhole.project_at(os.getcwd())
        if not project:
            raise click.UsageError(f"{os.getcwd()} is in no wormhole project.")
    conn = db.connect()
    found = query.hits if turns else query.search
    try:
        hits = found(
            conn,
            query_text,
            filters(project, agent, since, min_context, source, recipe, any_source),
            limit,
            match="words" if words else "substring",
        )
    except sqlite3.OperationalError as e:
        raise click.UsageError(f"bad query {query_text!r}: {e}") from e
    if turns:
        _report(out, [display.hit(h, query_text) for h in hits], quiet_key="at")
        if hits:
            _next(out, f"{hits[0]['id']}@{hits[0]['point']}", "resume {id}", "cat", "show")
        return
    _report(
        out,
        [display.row(h) | {"snippet": display.snippet(h["snippet"], query_text)} for h in hits],
    )
    if hits:
        _next(out, hits[0]["id"], "show {id} --turns", "cat --tools", "tree", "resume")


# More matches than a terminal shows, to scroll through.
PICKER_LIMIT = 200


def _at_terminal() -> bool:
    """A person typing, rather than an agent or a pipe: the one caller the picker is for."""
    return render.detect() is Format.HUMAN and sys.stdin.isatty()


@main.command(name="ls")
@filter_options
@click.option(
    "--sort",
    type=click.Choice(sorted(query.SORTS)),
    default="recent",
    show_default=True,
    help="Order by recency, peak context, or number of turns.",
)
@format_option
def list_sessions(
    project, agent, since, min_context, source, recipe, any_source, limit, sort, fmt, as_json, quiet
) -> None:
    """List sessions, most recent first. No text matching; use `search` for that."""
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    found = query.recent(
        conn, filters(project, agent, since, min_context, source, recipe, any_source), sort, limit
    )
    _report(out, [display.row(f) for f in found])
    if found:
        _next(out, found[0]["id"], "show {id} --turns", "cat --tools", "tree", "resume")


@main.command(name="latest")
@click.option(
    "--account",
    type=click.Choice(["all", *latest.ACCOUNTS]),
    default="all",
    show_default=True,
    help="Which Claude account's sessions.",
)
@click.option("-n", "--limit", default=latest.SHOWN, show_default=True, help="How many.")
@format_option
def latest_sessions(account: str, limit: int, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """List the sessions most recently active, with the last thing said in each.

    Read from the transcripts, not the index, so a session still running is
    shown as it is now.

    Typed at a terminal, with no --json, -q or --format, it opens an fzf picker
    instead, of the sessions running now until alt-, shows the others too:
    enter goes to the session, alt-x closes it, alt-t transfers it to the other
    account, alt-p, alt-w and alt-a show the personal account, the work one or
    both, ctrl-r rereads the transcripts, alt-/ toggles between this list and
    a search of all that was said in every session, alt-h lists the keys.
    """
    out = renderer(fmt, as_json, quiet)
    if not (fmt or as_json or quiet) and _at_terminal():
        code = picker.run_latest(agent=None if account == "all" else latest.ACCOUNTS[account])
        if code:
            sys.exit(code)
        return
    agents = list(latest.ACCOUNTS.values()) if account == "all" else [latest.ACCOUNTS[account]]
    found = latest.latest(agents, limit)
    _report(
        out,
        [
            {
                "id": f.session["id"],
                "when": display.date(f.active_at, with_time=True),
                "project": f.session["project"],
                "running": f.running,
                "title": f.session["title"],
                "last": " ".join(f.last.split())[:300],
            }
            for f in found
        ],
    )
    _next(out, found[0].session["id"], "cat {id} --last", "show --turns", "resume")


@main.command()
@click.argument("id")
@click.option("--turns", "turns_only", is_flag=True, help="Just my turns, without the header.")
@format_option
def show(id: str, turns_only: bool, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Show one session and the history of my turns in it.

    Each turn carries the context size at that point, so it is visible where
    the session grew expensive and where compaction cut it back.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session = _resolve(conn, id)
    said = query.turns(conn, session["id"])

    if as_json:
        out.record(dict(session) | {"turns": said})
        return
    if not turns_only:
        out.record(display.details(session))
        out.line("")
    out.table([display.turn(t) for t in said], quiet_key="at")
    # Addressed at the last turn, because a column of points is unusable until
    # something says where one goes, and this is the only place they are printed.
    at = f"@{display.point(said[-1]['uuid'])}" if said else ""
    _next(out, session["id"] + at, "cat {id} --tools", "cat --last", "tree", "resume")


@main.command()
@click.argument("id")
@format_option
def context(id: str, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Show the context `agent context` built for a session, and the command that builds it again.

    A context is pasted as a user turn, usually the first; `at` is that turn's
    point. A session given several has each, in order. `rebuild` reads today's
    sources, and a recipe at its current version rather than the commit recorded,
    so that a session built from it picks up what has been written back since.
    Exits 1 for a session that `agent context` built no context for.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session = _resolve(conn, id)
    given = [
        _given(turn["uuid"], built)
        for turn in query.turns(conn, session["id"])
        if (built := contexts.parse(turn["text"]))
    ]
    if not given:
        out.warn(f"{session['id']} was not given a context that `agent context` built.")
        raise NoResults()
    if out.fmt is Format.JSON:
        out.record({"id": session["id"], "contexts": given})
        return
    for i, record in enumerate(given):
        if i:
            out.line("")
        if out.fmt is not Format.QUIET:
            out.record({k: v for k, v in record.items() if k != "sources"})
            out.line("")
        out.table(record["sources"], quiet_key="uri")
    _next(out, f"{session['id']}@{given[0]['at']}", "cat {id}", "show", "resume")


def _given(uuid: str, built: contexts.Context) -> dict:
    """One context, with the `agent context` command line that builds it again."""
    if built.recipe:
        rebuild = ["agent", "context", str(built.recipe)]
    else:
        rebuild = [
            "agent",
            "context",
            *(["--purpose", built.purpose] if built.purpose else []),
            *(["--budget", str(built.budget)] if built.budget is not None else []),
            *(s.uri for s in built.sources),
        ]
    return {
        "at": display.point(uuid),
        "recipe": str(built.recipe) if built.recipe else None,
        "commit": built.commit,
        "purpose": built.purpose,
        "budget": built.budget,
        "exclusions": built.exclusions,
        "rebuild": shlex.join(rebuild),
        "sources": [{"uri": s.uri, "tokens": s.tokens} for s in built.sources],
    }


@main.command()
@click.argument("id")
@format_option
def tree(id: str, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Show where a session branched, where it was compacted, and what forked off it.

    Long runs where nothing was decided collapse to one line each, so what is
    left is the shape. Compaction starts a new root, because the boundary record
    has no parent — there is no path back across it.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session = _resolve(conn, id)
    shape = topology.of(conn, session)

    if as_json:
        out.record({"id": session["id"], **asdict(shape)})
        return
    out.line(f"{session['id']}  {session['project'] or '-'}  {session['title'] or ''}")
    if origin := shape.forked_from:
        out.line(f"  forked from {origin['parent']} at {display.point(origin['at_uuid'])}")
    for i, root in enumerate(shape.roots):
        _draw(out, root, prefix="", last=i == len(shape.roots) - 1)
    for fork in shape.forks:
        out.line(f"  fork → {fork['child']} at {display.point(fork['at_uuid'])}")
    _next(out, session["id"], "show {id} --turns", "cat --tools", "resume")


def _draw(out: Renderer, segment: topology.Segment, prefix: str, last: bool) -> None:
    """Each stretch is labelled with the point it ends at, which is what `resume` takes."""
    glyph = "└─ " if last else "├─ "
    out.line(f"{prefix}{glyph}{display.point(segment.end)}  {display.describe(segment)}")
    below = prefix + ("   " if last else "│  ")
    for i, child in enumerate(segment.children):
        _draw(out, child, below, i == len(segment.children) - 1)


@main.command(
    epilog="""\b
Examples
  $ agent sessions cat claude:7e90a7c6 --tools         # the whole thing
  $ agent sessions cat claude:7e90a7c6 --last          # only the turn just had
  $ agent sessions cat claude:7e90a7c6@9f3c1d20        # only the turn around a point
  $ agent sessions cat claude:7e90a7c6@9f3c1d20 --upto # everything up to that turn's end
"""
)
@click.argument("id", metavar="ID[@POINT]")
@click.option("--tools", is_flag=True, help="Include tool calls and their output.")
@click.option("--calls", is_flag=True, help="Include tool calls, one line each, without output.")
@click.option("--whole", is_flag=True, help="Include branches that were abandoned.")
@click.option("--last", is_flag=True, help="Only the most recent turn.")
@click.option("--upto", is_flag=True, help="Everything up to the end of the point's turn.")
@click.option(
    "--highlight", metavar="TEXT", help="Mark TEXT's words and start a few lines above the first."
)
@click.option("--styled", is_flag=True, help="Render for a terminal with mdcat.")
def cat(
    id: str,
    tools: bool,
    calls: bool,
    whole: bool,
    last: bool,
    upto: bool,
    highlight: str | None,
    styled: bool,
) -> None:
    """Print a session as markdown, read from the transcript itself.

    Not from the index, which holds no tool output: `--tools` is the only way
    to see what was actually run.

    A turn is what I asked and everything that followed. `--last` gives the one
    just had; `@<point>` gives the one that point falls in, taking the points
    `show --turns` and `tree` print.

    Read to where the transcript has got to, not to the leaf recorded in it:
    that leaf lags, and a session is usually asked for on account of the answer
    it ends with.

    A session the index has not seen yet is read from its transcript without
    syncing, since a sync takes seconds; only its points are unknown until then.

    `--styled` renders the markdown with mdcat, syntax-highlighting code, at the
    width of the fzf preview it is shown in, else of the terminal.
    """
    conn = db.connect()
    session, at = _readable(conn, id)
    if upto and (not at or whole or last):
        raise click.UsageError(
            "--upto takes a point on the live thread, without --last or --whole."
        )
    if at and last:
        raise click.UsageError("--last and a point name different turns. Ask for one of them.")
    source = index.SOURCES[session["agent"]]
    path = Path(session["path"])
    if not path.exists():
        raise click.UsageError(f"{path} is gone. Run `agent sessions sync`.")
    conversation = source.blocks(path, tip=True, whole=whole)
    abandoned = False
    if at and not upto and models.turn_at(conversation, at) is None:
        # Search finds points on branches that were abandoned: read one there.
        try:
            conversation = source.blocks(path, through=at)
        except KeyError:
            raise click.UsageError(
                f"{display.point(at)} is indexed but not in {path}. Run `agent sessions sync`."
            ) from None
        abandoned = True
    if upto:
        conversation = _upto(conversation, at)
    elif at or last:
        conversation = _one_turn(conversation, at, last)
    text = "".join(source.render_blocks(conversation, tools=tools, calls=calls))
    if abandoned:
        text = "*This turn is on a branch that was abandoned.*\n" + text
    if styled:
        text = _mdcat(text)
    _write(_highlighted(text, highlight) if highlight else iter([text]))


def _readable(conn: sqlite3.Connection, id: str) -> tuple[dict, str]:
    """`_resolve_point`, but a session only on disk is read from there rather than synced."""
    named, at = query.split_point(id)
    if query.get(conn, named) is None and (found := latest.transcript(named)):
        if at:
            raise click.UsageError(
                f"{named} is not indexed yet, so its points are unknown. Run `agent sessions sync`."
            )
        agent, path = found
        return {"agent": agent, "path": str(path)}, ""
    return _resolve_point(conn, id)


def _mdcat(markdown: str) -> str:
    """Markdown rendered for a terminal by mdcat, or left as it is if mdcat cannot."""
    if not shutil.which("mdcat"):
        click.echo("Warning: mdcat is not on PATH; showing plain markdown.", err=True)
        return markdown
    columns = os.environ.get("FZF_PREVIEW_COLUMNS") or str(shutil.get_terminal_size().columns)
    rendered = subprocess.run(
        ["mdcat", "--ansi", "--local", "--columns", columns, "-"],
        input=markdown,
        capture_output=True,
        text=True,
        check=False,
    )
    if rendered.returncode:
        click.echo(f"Warning: mdcat failed; showing plain markdown. {rendered.stderr}", err=True)
        return markdown
    return rendered.stdout


# Lines shown above the first match, so it is read in its context.
LEAD = 3

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _highlighted(text: str, query_text: str) -> Iterator[str]:
    """`text` from just above where the query first matches, with its words marked.

    Matched against the text without its styling. A word that styling splits,
    as syntax highlighting can within code, is found but not marked.
    """
    needles = picker.highlighted(query_text)
    lines = text.splitlines()
    lowered = [ANSI.sub("", line).lower() for line in lines]
    # Where every word is on one line if there is such a line, else where any is.
    first = next(
        (i for i, line in enumerate(lowered) if all(n.lower() in line for n in needles)),
        next((i for i, line in enumerate(lowered) if any(n.lower() in line for n in needles)), 0),
    )
    start = max(0, first - LEAD)
    if start:
        yield f"{picker.DIM}… {display.plural(start, 'line')} above{picker.RESET}\n"
    for line in lines[start:]:
        yield picker.highlight(line, needles) + "\n"


def _upto(conversation: list[Block], at: str) -> list[Block]:
    """The conversation as it stood when the point's turn ended: where resuming at it forks."""
    keys = [t.key for t in models.turns(conversation)]
    following = keys[keys.index(_turn_at(conversation, at).key) + 1 :]
    if not following:
        return conversation
    return conversation[
        : next(
            i for i, b in enumerate(conversation) if isinstance(b, Said) and b.uuid == following[0]
        )
    ]


def _turn_at(conversation: list[Block], at: str) -> models.Turn:
    turn = models.turn_at(conversation, at)
    if turn is None:
        raise click.UsageError(
            f"{display.point(at)} is in no turn of this session."
            " Try a point from `agent sessions show --turns`."
        )
    return turn


def _one_turn(conversation: list[Block], at: str, last: bool) -> list[Block]:
    said = models.turns(conversation)
    if not said:
        raise click.UsageError("nothing was asked in this session, so it holds no turn.")
    return (said[-1] if last else _turn_at(conversation, at)).whole


def _write(chunks: Iterator[str]) -> None:
    for chunk in chunks:
        sys.stdout.write(chunk)


@main.command(
    epilog="""\b
Examples
  $ agent sessions resume claude:7e90a7c6             # where it was left
  $ agent sessions resume claude:7e90a7c6 --fork      # branch, leaving it as it is
  $ agent sessions resume claude:7e90a7c6@9f3c1d20    # from a point inside it
  $ agent sessions resume claude:7e90a7c6 --remote    # to carry on from a phone
"""
)
@click.argument("id", metavar="ID[@POINT]")
@click.option("--fork", is_flag=True, help="Branch into a new session, leaving this one as it is.")
@click.option("--remote", is_flag=True, help="Hand it to the agent's remote control, for a phone.")
@format_option
def resume(id: str, fork: bool, remote: bool, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Pick a session back up, in the worktree it belongs to.

    A session that is already running is not started again: you are taken to
    the pane it is sitting in, whoever started it. Otherwise wormhole splits a
    pane in the project's window and resumes it there.

    `<id>@<point>` picks it up from a point inside it rather than from where it
    was left — before a compaction, or before a turn that went wrong. `tree`
    and `show --turns` print the points. Resuming at one is always a fork: what
    starts is a new session ending there, and this one is left as it is.

    `--remote` starts it with the agent's own remote control on, so it can be
    carried on from a phone. The agent can already do that for the session in
    front of you; picking up an older one is the part it cannot do, because its
    session picker runs only in the terminal.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session, at = _resolve_point(conn, id)
    resumed = resume_session(session, fork=fork, at=at, remote=remote)
    out.record(asdict(resumed))
    if resumed.was_running and not fork:
        out.hint(
            f"Already running ({resumed.was_running}); focused its pane rather than starting again."
        )
    if remote and resumed.was_running and not fork:
        out.hint("Remote control cannot be put on it from out here; type /rc in it.")
    if resumed.remote_home:
        out.hint(f"Carry it on at {resumed.remote_home}, or in the Claude app.")
    if resumed.at:
        out.hint(f"{resumed.resumed_as} is new; run `agent sessions sync` to index it.")


@main.command(name="close")
@click.argument("id")
def close_session(id: str) -> None:
    """Quit a running session, as pressing C-d twice in its tmux pane would.

    Only an idle interactive session with nothing typed into its input is
    closed. Otherwise this fails, saying what if anything was done.
    """
    conn = db.connect()
    try:
        print(operations.close(conn, id))
    except operations.Refused as e:
        raise click.UsageError(str(e)) from e


@main.command(name="send")
@click.argument("id")
@click.argument("message")
def send_message(id: str, message: str) -> None:
    """Start a session that is not running, in its project, with MESSAGE as its first prompt.

    A running session is refused: Claude Code has no supported way to put a
    message into one from outside it.
    """
    conn = db.connect()
    try:
        print(operations.send(conn, id, message))
    except operations.Refused as e:
        raise click.UsageError(str(e)) from e


@main.command()
@click.argument("id")
def transfer(id: str) -> None:
    """Move a session that is not running to the other Claude account (work <-> personal).

    The transcript, the files beside it, and its prompt history move together,
    or nothing moves. A copy is kept under ~/.agent-sessions/transferred.
    """
    conn = db.connect()
    try:
        print(operations.transfer(conn, id))
    except operations.Refused as e:
        raise click.UsageError(str(e)) from e


@main.command(
    name="relocate",
    epilog="""\b
Examples
  $ agent sessions relocate ~/src/gitu ~/src/delta-tui
  $ wormhole project rename gitu delta-tui | agent sessions relocate -
""",
)
@click.argument("paths", nargs=-1, required=True, metavar="OLD NEW [OLD NEW]... | -")
@click.option("--dry-run", is_flag=True, help="Say what would change, and change nothing.")
def relocate_sessions(paths: tuple[str, ...], dry_run: bool) -> None:
    """Move the sessions had in a directory that has moved, for every agent.

    Rewrites each agent's record of OLD to NEW and renames the directories named
    after it, so an agent started in NEW offers the sessions had in OLD. With
    `-`, reads one OLD<tab>NEW per line from stdin. Agents must not be running in
    OLD. Run `agent sessions sync` afterwards. Binary files that mention OLD, such
    as Antigravity's conversation databases, are listed and left unchanged.
    """
    if paths == ("-",):
        moves = relocate.parse_moves(sys.stdin.read())
    elif len(paths) % 2 == 0:
        moves = [(_absolute(o), _absolute(n)) for o, n in zip(paths[::2], paths[1::2], strict=True)]
    else:
        raise click.UsageError("Give paths in OLD NEW pairs, or - to read them from stdin.")
    try:
        changes = relocate.relocate(moves, Path.home(), dry_run=dry_run)
    except relocate.Refused as e:
        raise click.UsageError(str(e)) from e
    verbs = {"rename": "rename", "rewrite": "rewrite", "binary": "unchanged (binary)"}
    for change in changes:
        to = f" -> {change.to}" if change.to else ""
        verb = verbs[change.kind]
        if dry_run and change.kind != "binary":
            verb = f"would {verb}"
        print(f"{verb} {change.path}{to}")


def _absolute(path: str) -> str:
    return str(Path(path).expanduser().absolute())


@main.command()
@click.argument("id")
@click.argument("title")
@format_option
def rename(id: str, title: str, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Give a session a title of my own, in place of the one it was given.

    Written where the agent keeps its own titles, so it survives a sync and
    shows in the agent's own UI too.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session = _resolve(conn, id)
    index.SOURCES[session["agent"]].retitle(Path(session["path"]), title)
    db.set_title(conn, session["id"], title)
    conn.commit()
    out.record({"id": session["id"], "title": title})


@main.command(
    epilog="""\b
Examples
  $ agent sessions forget claude:7e90a7c6       # by the id Claude prints as it exits
  $ agent sessions forget 7e90a7c6              # or any unambiguous prefix of it
"""
)
@click.argument("id")
@format_option
def forget(id: str, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Take a session out of the index, and its transcript out of the agent's reach.

    Not a delete: the transcript is moved to `~/.agent-sessions/forgotten`, and
    moving it back is all it would take. Its prompts stop being offered at the
    agent's input line, which is the other half of being gone.

    A session still running cannot be forgotten — its agent has the file open —
    so this is for after quitting one, with the id it printed on its way out.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    out.record(asdict(forget_session(conn, _name(conn, id))) | {"forgotten": True})


def _name(conn: sqlite3.Connection, id: str) -> str:
    """The session that id names, indexed or not.

    The id to hand this is the one Claude prints as it exits, and that session
    has not been synced: it ended a moment ago. So an id naming a transcript
    that is there is taken as it is; a prefix still has to be looked up.
    """
    agent, _, native_id = id.rpartition(":")
    for name, source in index.SOURCES.items():
        if agent in ("", name) and source.locate(native_id):
            return f"{name}:{native_id}"
    return _resolve(conn, id)["id"]


@main.command(
    epilog="""\b
Examples
  $ agent sessions issue claude:7e90a7c6      # reach it from a phone
"""
)
@click.argument("id")
@format_option
def issue(id: str, fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Put a session on the control channel, so it can be carried on from anywhere.

    An issue in a private repo, whose body says which session it is. A comment
    of mine on it is a prompt; `attend` notices it, runs the turn here, and
    posts what came back. Nothing listens on this machine for any of it.

    Asking twice gives the same issue: which session an issue is for is written
    in the issue, not in the index.
    """
    out = renderer(fmt, as_json, quiet)
    conn = db.connect()
    session = _resolve(conn, id)
    opened = attend.issue_for(channel.Channel(), session)
    out.record({"id": session["id"], "issue": opened.number, "url": opened.url})
    out.hint(f"Comment on {opened.url} to carry it on. `agent sessions attend` must be running.")


@main.command(name="attend")
@click.option(
    "--interval",
    default=attend.INTERVAL,
    show_default=True,
    help="Seconds between polls. A poll that finds nothing costs no rate limit.",
)
@click.option("--once", "single", is_flag=True, help="One pass, rather than staying up.")
@click.option("--verbose", is_flag=True, help="Say something on every poll, not just events.")
@click.option("--reset", is_flag=True, help="Clear the breaker and say what tripped it.")
@click.option(
    "--no-limits",
    is_flag=True,
    help="Disable the breaker, spend ceilings, rate, resubmission and staleness checks.",
)
def attend_channel(
    interval: float, single: bool, verbose: bool, reset: bool, no_limits: bool
) -> None:
    """Answer prompts left on the control channel, until interrupted.

    Polls for comments, runs each turn in the worktree its session belongs to,
    and posts the result back. A turn runs under my own settings, so a comment
    on the issue is allowed whatever I am allowed.
    """
    if reset:
        was = limits.reset()
        click.echo(f"Cleared: {was}" if was else "It was not tripped.")
        return
    log.VERBOSE = verbose
    limits.ENABLED = not no_limits
    conn = db.connect()
    control = channel.Channel()
    log.say(f"attending {control.repo}, every {interval:g}s")
    if single:
        attend.once(control, conn)
        return
    with suppress(KeyboardInterrupt):
        _attending(lambda: attend.loop(control, conn, interval))


@main.command()
@click.option("--port", default=web.PORT, show_default=True, help="Which port to listen on.")
@click.option("--host", default=web.HOST, show_default=True, help="Which address to bind.")
@click.option("--lan", is_flag=True, help="Serve to the rest of the network, for a phone.")
@click.option("--attend", "attending_too", is_flag=True, help="Answer the control channel too.")
@click.option("--verbose", is_flag=True, help="Say something on every poll, not just events.")
@click.option("--open/--no-open", "open_browser", default=True, help="Open a browser at it.")
@click.option("--reload", "reloading", is_flag=True, help="Restart when the source changes.")
def serve(
    port: int,
    host: str,
    lan: bool,
    attending_too: bool,
    verbose: bool,
    open_browser: bool,
    reloading: bool,
) -> None:
    """Serve the index in a browser, where a link is enough to resume.

    `/resume/<id>` resumes on a GET, so that URL is clickable from anywhere a URL
    can be clicked — a note, a chat message, an agent's output — not only from
    this UI. Runs until interrupted.

    `--lan` serves it to the rest of the network, which is how a phone gets to
    it, and prints a QR code so nobody has to read an address out. Everything
    on that network can then reach every conversation you have had, and resume
    one, so it is asked for rather than assumed.

    `--attend` answers the control channel alongside, so leaving this running
    is the whole of the setup. Serving is reading and attending runs an agent,
    which is why one does not imply the other.

    `--reload` restarts it whenever a file in the package changes, for working
    on it. It cannot be combined with `--attend`: a restart would kill a turn
    the control channel is running.
    """
    if reloading and attending_too:
        raise click.UsageError("--reload cannot be combined with --attend.")
    if lan:
        host = web.EVERY_INTERFACE
    local = f"http://{web.HOST}:{port}/"
    print(f"agent sessions at {local}", file=sys.stderr)
    if lan:
        _announce(web.reachable(port))
    log.VERBOSE = verbose
    server = _bound(host, port)
    if attending_too:
        _attend_beside(server)
        return
    if open_browser:
        webbrowser.open(local)
    if reloading:
        reload.start()
    with suppress(KeyboardInterrupt), server:
        server.serve_forever()


def _bound(host: str, port: int) -> Any:
    """The socket, before anything else is started. Say who has it if it is taken."""
    try:
        return web.listener(host, port)
    except OSError as e:
        raise click.UsageError(
            f"cannot listen on {host}:{port} ({e.strerror})."
            " Another agent sessions serve is the usual reason."
        ) from e


def _attend_beside(server: Any) -> None:
    """The channel in this thread, the pages in another. Both stop on one interrupt.

    This way round because a failure attending is one I should see, and the
    socket is already bound by the time the thread gets it.
    """
    control = channel.Channel()
    log.say(f"attending {control.repo}, every {attend.INTERVAL:g}s")
    Thread(target=server.serve_forever, daemon=True).start()
    with suppress(KeyboardInterrupt), server:
        _attending(lambda: attend.loop(control, db.connect()))


def _attending(run: Callable[[], None]) -> None:
    """Only one loop may attend, and a second should say so rather than fight."""
    try:
        run()
    except attending.AlreadyAttending as e:
        raise click.UsageError(str(e)) from e
    except channel.NotAuthorized as e:
        raise click.UsageError(
            f"{e} Check AGENT_WORK_APP_ID and AGENT_WORK_APP_KEY, or `gh auth status`."
        ) from e


def _announce(urls: list[str]) -> None:
    """A QR of the first address, and the rest in writing for a phone that cannot scan."""
    for url in urls:
        print(f"           and at {url}", file=sys.stderr)
    # Compact, because a cell per module is twice as tall as it is wide and the
    # code comes out too big for a terminal to show at once.
    segno.make(urls[0]).terminal(out=sys.stderr, border=2, compact=True)


@main.command(
    epilog="""\b
Examples
  $ agent sessions agent                                    # pi, knowing this tool
  $ agent sessions agent --with qwen
  $ agent sessions agent --model anthropic/claude-opus-5
  $ agent sessions agent "pick up the compaction work"      # your own first task
"""
)
@click.option(
    "--with",
    "program",
    type=click.Choice(sorted(agents.DEFAULT_MODELS)),
    default="pi",
    show_default=True,
    help="Which coding agent to start.",
)
@click.option("--model", help="Which model it should run, named as that agent names it.")
@click.argument("prompt", required=False)
def agent(program: str, model: str | None, prompt: str | None) -> None:
    """Start a coding agent that already knows this tool.

    The whole skill goes in the opening message, so it is in context from the
    first turn rather than merely discoverable. Neither agent can pre-fill its
    input without submitting it, so the message carries a task too: PROMPT if
    given, otherwise a look at your recent sessions.

    This process is replaced by the agent, in the current directory.
    """
    agents.start(program, model or "", prompt or "")


@main.group(name="skills")
def skills_group() -> None:
    """Manage the agent-sessions skill, so an agent knows this tool from turn one."""


@skills_group.command(name="add")
@format_option
def skills_add(fmt: str | None, as_json: bool, quiet: bool) -> None:
    """Install the skill into ~/.agents/skills. Symlink from elsewhere if wanted."""
    out = renderer(fmt, as_json, quiet)
    path = skill.install()
    out.record({"path": str(path), "bytes": path.stat().st_size})


@skills_group.command(name="preview")
def skills_preview() -> None:
    """Print the skill without installing it."""
    sys.stdout.write(skill.generate())


def _resolve(conn: sqlite3.Connection, id: str) -> dict:
    session = latest.find(conn, id)
    if session is None:
        raise click.UsageError(_unresolved(conn, id))
    return session


def _unresolved(conn: sqlite3.Connection, id: str) -> str:
    """Points and sessions are both bare hex, and only some commands take both.

    Either way of confusing them is checkable, so neither has to be reported as
    a session that is not there under advice to lengthen a prefix that cannot
    resolve it however long it gets.
    """
    named, at = query.split_point(id)
    if at:
        return (
            f"this command takes a session, not a point. Try `{named}`,"
            f" or `agent sessions cat {id}` for that turn alone."
        )
    bare = id.partition(":")[2] or id
    if holder := query.session_of(conn, bare):
        return f"{bare} is a point in {holder}, not a session. Try `{holder}@{bare}`."
    return f"no single session matches {id!r}. Try `agent sessions search` or a longer prefix."


def _resolve_point(conn: sqlite3.Connection, id: str) -> tuple[dict, str]:
    """`<id>`, or `<id>@<point>` naming somewhere inside it. Both resolve by prefix."""
    id, at = query.split_point(id)
    session = _resolve(conn, id)
    if not at:
        return session, ""
    point = query.node(conn, session["id"], at)
    if point is None:
        raise click.UsageError(
            f"no single point in {session['id']} matches {at!r}."
            " Try `agent sessions tree` or a longer prefix."
        )
    return session, point["uuid"]


def _report(out: Renderer, rows: list[dict], quiet_key: str = "id") -> None:
    out.table(rows, quiet_key=quiet_key)
    if not rows:
        raise NoResults()


def _next(out: Renderer, id: str, ready: str, *others: str) -> None:
    """One command ready to run, then the rest of the vocabulary.

    A worked example saves an agent a call on --help. Spelling the id out
    three times would not: one runnable command and the other verbs is
    enough to act on.
    """
    out.hint(f"Next: agent sessions {ready.format(id=id)}   (also: {', '.join(others)})")


def run(argv: list[str] | None = None) -> int:
    """The agent sessions entry point."""
    try:
        main.main(args=argv)
    except SystemExit as e:
        return cast(int, e.code)


if __name__ == "__main__":
    sys.exit(run())
