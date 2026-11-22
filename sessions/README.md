# agent-sessions

Indexes Claude Code sessions. Search, inspect, resume — from terminal, browser,
or GitHub issue.

Two Claude accounts are indexed: `~/.claude` (ids `claude:…`) and
`~/.claude-personal` (ids `claude-personal:…`, resumed with `CLAUDE_CONFIG_DIR`
set).


## Install

    uv sync
    uv run agent sessions sync

## Commands

    agent sessions sync                                 # update the index
    agent sessions search                               # type; Enter resumes the session
    agent sessions search "worktree relocation" --here  # only the project run in
    agent sessions search relocat --turns                # each matching turn, as ID@POINT
    agent sessions ls -p wormhole --since 2w             # list sessions, filtered
    agent sessions latest --account personal             # most recently active, read live
    agent sessions show claude:7e90a7c6 --turns           # turns, with context size
    agent sessions context claude:7e90a7c6               # the context it was started from
    agent sessions tree claude:7e90a7c6                    # branch/compaction/fork topology
    agent sessions cat claude:7e90a7c6 --tools              # full transcript incl. tool calls
    agent sessions cat claude:7e90a7c6 --last                # most recent turn, as markdown
    agent sessions resume claude:7e90a7c6                     # resume
    agent sessions resume claude:7e90a7c6@9f3c1d20             # resume from an earlier point
    agent sessions resume claude:7e90a7c6 --remote               # resume via remote control (phone)
    agent sessions rename claude:7e90a7c6 doing                   # set a title
    agent sessions forget 7e90a7c6                                  # remove from index
    agent sessions close claude:7e90a7c6                             # quit it, as C-d C-d would
    agent sessions transfer claude:7e90a7c6                          # move it to the other account
    agent sessions issue claude:7e90a7c6 / attend                    # GitHub control channel, below
    agent sessions serve [--lan] [--reload]                             # web UI
    agent sessions agent [--with pi|qwen] [prompt]                      # start an agent with this skill loaded
    agent sessions skills add                                            # install the skill

Output: table (terminal), TSV (coding agent), or `--json`.

`search` at a terminal opens an fzf picker. Each keystroke reruns the search
and lists the matching turns of every session, work and personal. Enter
resumes the session where it is now; alt-Enter resumes at that turn, which
forks it. alt-. limits to the current wormhole project, alt-p shows only the
personal account, alt-w only the work one and alt-a both (shown as p and w at
the bottom), alt-m switches to stemmed word matching, ctrl-s filters the rows
shown, and alt-h lists the keys. The index is synced in the background while you type.

`latest` at a terminal opens a picker of the sessions running now, idle or
busy, most recently active first, read from the transcripts as `/latest` is.
alt-, shows the sessions not running too. Enter goes to a session, leaving the
picker running; alt-s on one that is not running writes a message to start it
with, and on one that is running goes to it. alt-x closes a session, alt-t
transfers it to the other account, alt-p, alt-w and alt-a choose the accounts
as in `search`, and ctrl-r rereads the transcripts.

`agent sessions-window` switches to the picker's own tmux window, opening it if
need be, so the picker is found as it was left, and has it refresh;
`agent sessions-window toggle` goes back to the last window from it. Nothing
runs while the picker is out of sight: it refreshes only then and on ctrl-r.

## Web UI

`agent sessions serve` — browser view of the index, resume by click.
`/latest` shows the five sessions most recently active in the work or
personal account, each with the end of its transcript. It reads the
transcripts rather than the index, so reloading the page updates it. Each
session has a button to close it if it is running, or to transfer it to the
other account if it is not.

`close` and `transfer` either complete or change nothing, and say which.
`close` only acts on an idle session with nothing typed into its input, in
the tmux pane Claude recorded for it. `transfer` moves the transcript, the
files beside it, `session-env/<id>/` and its `history.jsonl` lines; it refuses
if anything else in the config dir mentions the session.
`http://localhost:7118/resume/claude:7e90a7c6` resumes directly. `--lan`:
serve on LAN, print a QR code for phone access. `?remote=1` on a resume link:
hand off to Claude Code remote control.


## Develop

    uv run pytest
    AGENT_SESSIONS_INTEGRATION=1 uv run pytest tests/test_integration.py  # own tmux server
    uv run ruff format . && uv run ruff check .
    uv run ty check
    ./rename-project agent-sessions <new-name>   # if it needs another name

Requires [wormhole](https://github.com/dandavison/wormhole) running: it owns
project identity and terminal actuation. If down, agent-sessions fails rather
than degrading.
