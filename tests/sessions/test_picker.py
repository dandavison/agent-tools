"""The interactive search: rows fzf lists for a query, and the fzf command around them."""

import re
import shlex
import sys
from pathlib import Path

import fzfui
import pytest

from agent_sessions import colors, db, latest, picker, query
from agent_sessions.models import Node, Said, Session

NOW = 1_785_000_000
SESSIONS = f"{shlex.quote(sys.executable)} -m agent_sessions.cli"


def session(id: str, **kw) -> Session:
    return Session(
        id=id,
        agent=kw.pop("agent", "claude"),
        native_id=id.split(":")[1],
        path=f"/t/{id}.jsonl",
        ended_at=kw.pop("ended_at", NOW),
        **kw,
    )


@pytest.fixture
def conn(tmp_path: Path):
    conn = db.connect(tmp_path / "index.db")
    for s in [
        session("claude:w1", project="wormhole", title="relocating worktrees"),
        session(
            "claude-personal:p1",
            agent="claude-personal",
            project="agent-tools",
            title="session search",
            ended_at=NOW - 100,
        ),
    ]:
        db.write_session(conn, s)
    db.write_nodes(
        conn,
        [
            Node("claude:w1", "u1", None, 0, "user", NOW - 20, "why is conform relocating"),
            Node("claude:w1", "a1", "u1", 1, "assistant", NOW - 10, "It reconciles worktrees."),
            Node("claude-personal:p1", "u2", None, 0, "user", NOW - 200, "search\nworktrees"),
        ],
    )
    db.reindex_fts(conn)
    conn.commit()
    return conn


STATE = {"scope": "", "accounts": "both", "match": "substring"}

PLAIN = re.compile(r"\x1b\[[0-9;]*m")


def rows(conn, text: str, **state: str) -> list[list[str]]:
    found = picker.rows(conn, text, STATE | state, query.Filters(), 50)
    return [line.split("\t") for line in found]


# --- rows --------------------------------------------------------------------


def test_a_row_is_the_point_to_resume_at_the_session_and_what_is_shown(conn) -> None:
    [row] = rows(conn, "reconciles")
    assert row[:2] == ["claude:w1@a1", "claude:w1"]
    assert len(row) == 5 and row[3] == ""
    shown = PLAIN.sub("", row[-1])
    assert "wormhole" in shown and "relocating worktrees" in shown and "reconciles" in shown


def test_each_matching_turn_is_a_row(conn) -> None:
    assert [r[0] for r in rows(conn, "worktrees")] == ["claude:w1@a1", "claude-personal:p1@u2"]


def test_the_match_is_highlighted(conn) -> None:
    [row] = rows(conn, "reconciles")
    assert "\x1b[" in row[-1].split("reconciles")[0][-12:]


def test_rows_are_one_line_each(conn) -> None:
    """A message that matched may run over several lines; a row may not."""
    found = picker.rows(conn, "worktrees", STATE, query.Filters(), 50)
    assert len(found) == 2 and not any("\n" in line for line in found)


def test_scope_narrows_to_a_project(conn) -> None:
    assert [r[1] for r in rows(conn, "worktrees", scope="wormhole")] == ["claude:w1"]


def test_accounts_narrow_to_one(conn) -> None:
    assert [r[1] for r in rows(conn, "worktrees", accounts="personal")] == ["claude-personal:p1"]
    assert [r[1] for r in rows(conn, "worktrees", accounts="work")] == ["claude:w1"]


def test_agy_sessions_appear_in_search_and_can_be_isolated(conn) -> None:
    db.write_session(
        conn,
        session(
            "agy:g1",
            agent="agy",
            project="agent-tools",
            title="agy search",
            ended_at=NOW - 50,
        ),
    )
    db.write_nodes(conn, [Node("agy:g1", "s000000", None, 0, "user", NOW - 50, "worktrees in agy")])
    db.reindex_fts(conn)
    conn.commit()

    all_rows = rows(conn, "worktrees")
    assert [r[1] for r in all_rows] == ["claude:w1", "agy:g1", "claude-personal:p1"]
    assert PLAIN.sub("", all_rows[1][-1]).startswith("g ")
    assert [r[1] for r in rows(conn, "worktrees", accounts="agy")] == ["agy:g1"]


def test_the_account_is_shown(conn) -> None:
    shown = [PLAIN.sub("", r[-1]) for r in rows(conn, "worktrees")]
    assert shown[0].startswith("w ") and shown[1].startswith("p ")


def test_word_matching_is_stemmed(conn) -> None:
    assert rows(conn, "reconciling") == []
    assert [r[0] for r in rows(conn, "reconciling", match="words")] == ["claude:w1@a1"]


def test_an_empty_query_lists_the_most_recent_sessions(conn) -> None:
    assert [r[:2] for r in rows(conn, "")] == [
        ["claude:w1", "claude:w1"],
        ["claude-personal:p1", "claude-personal:p1"],
    ]


def test_a_malformed_word_query_lists_nothing_rather_than_failing(conn) -> None:
    assert rows(conn, '"unclosed AND', match="words") == []


# --- the fzf command ---------------------------------------------------------


def bound(args: list[str]) -> dict[str, str]:
    return dict(args[i + 1].split(":", 1) for i, a in enumerate(args) if a == "--bind")


def test_one_app_lists_the_latest_sessions_and_alt_slash_toggles_searching() -> None:
    app = picker.app(here="wormhole")
    args = app.fzf_args()
    assert "--disabled" not in args
    assert bound(args)["start"].startswith("unbind(change)+")
    assert bound(args)["alt-/"] == app.switch_action()
    assert "ctrl-s" not in bound(args) and "ctrl-/" not in bound(args)


def test_search_starts_the_app_searching_and_latest_starts_it_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        fzfui.Live,
        "run",
        lambda self, query="", values=None, searching=False: (
            started.append((query, searching)) or 0
        ),
    )
    picker.run("worktrees", None, False, False, None, query.Filters(), 50)
    picker.run_latest(None)
    assert started == [("worktrees", True), ("", False)]


def test_enter_goes_to_the_session_and_alt_enter_resumes_at_the_turn() -> None:
    keys = bound(picker.app(here="wormhole").fzf_args())
    assert f"execute({SESSIONS} resume \\{{2}} || read -rsn1)" in keys["enter"]
    assert keys["alt-enter"] == f"execute({SESSIONS} resume {{1}} || read -rsn1)"


def test_esc_does_not_switch_between_the_list_and_the_search() -> None:
    """alt-/ toggles; esc only stops writing a message, or exits."""
    esc = bound(picker.app(here=None).fzf_args())["esc"]
    assert "_switch" not in esc


def test_the_preview_is_chosen_for_the_mode() -> None:
    app = picker.app(here=None)
    args = app.fzf_args()
    assert "--last --calls" in args[args.index("--preview") + 1]
    assert app.search_preview is not None
    assert app.search_preview.endswith("-m agent_sessions.picker preview {1} {q}")


def test_a_preview_of_a_matching_turn_has_the_match_in_view() -> None:
    assert picker.preview_args("claude:w1@a1", "worktrees") == [
        "cat",
        "claude:w1@a1",
        "--styled",
        "--highlight",
        "worktrees",
    ]


def test_a_preview_of_a_recent_session_is_its_last_turn() -> None:
    """With no query the rows are sessions, not turns, and the last turn is what is wanted."""
    assert picker.preview_args("claude:w1", "") == ["cat", "claude:w1", "--styled", "--last"]


def test_the_mode_line_shows_the_accounts_searched() -> None:
    args = picker.app(here="wormhole").fzf_args()
    assert args[args.index("--footer") + 1] == "p w g"


def test_alt_dot_limits_to_the_project_run_in() -> None:
    assert "_toggle scope" in bound(picker.app(here="wormhole").fzf_args())["alt-."]


def test_outside_a_project_there_is_no_project_to_limit_to() -> None:
    assert "alt-." not in bound(picker.app(here=None).fzf_args())


def test_accounts_are_chosen_by_key_and_matching_is_toggled() -> None:
    keys = bound(picker.app(here=None).fzf_args())
    assert keys["alt-p"].endswith("_toggle accounts personal)")
    assert keys["alt-w"].endswith("_toggle accounts work)")
    assert keys["alt-g"].endswith("_toggle accounts agy)")
    assert keys["alt-a"].endswith("_toggle accounts both)")
    assert "_toggle match" in keys["alt-m"]


def test_typing_does_not_lose_line_editing_keys() -> None:
    keys = bound(picker.app(here="wormhole").fzf_args())
    assert not {"ctrl-a", "ctrl-e", "ctrl-w", "ctrl-u", "ctrl-f", "ctrl-b"} & set(keys)


# --- latest: the sessions most recently active --------------------------------


def found(id: str, agent: str, running: str = "", last: str = "done") -> latest.Latest:
    return latest.Latest(
        session={"id": id, "agent": agent, "project": "wormhole", "title": f"title of {id}"},
        active_at=NOW,
        running=running,
        tail=[Said("assistant", last)],
    )


@pytest.fixture
def recent(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The agents each read asked for, with the reads answered from memory."""
    asked: list[list[str]] = []

    def read(agents: list[str], n: int, running_only: bool = False) -> list[latest.Latest]:
        asked.append(agents)
        sessions = [
            found("claude:w1", "claude", running="idle", last="It reconciles\nworktrees."),
            found("claude-personal:p1", "claude-personal"),
        ]
        return [f for f in sessions if f.running or not running_only]

    monkeypatch.setattr(picker.latest, "latest", read)
    monkeypatch.setattr(picker.resume, "url", lambda session, running: f"go {session['id']}")
    return asked


LATEST = {"accounts": "both", "others": "shown"}


def test_a_latest_row_is_the_session_and_what_is_shown(recent) -> None:
    first = picker.latest_rows(LATEST, 30)[0].split("\t")
    assert first[:2] == ["claude:w1", "claude:w1"]
    shown = PLAIN.sub("", first[-1])
    assert "wormhole" in shown and "title of claude:w1" in shown
    assert "It reconciles worktrees." in shown


def test_a_running_session_says_so(recent) -> None:
    shown = [PLAIN.sub("", r.split("\t")[-1]) for r in picker.latest_rows(LATEST, 30)]
    assert "● idle" in shown[0] and "●" not in shown[1]


def test_latest_reads_the_accounts_chosen(recent) -> None:
    picker.latest_rows(LATEST, 30)
    picker.latest_rows(LATEST | {"accounts": "personal"}, 30)
    picker.latest_rows(LATEST | {"accounts": "work"}, 30)
    picker.latest_rows(LATEST | {"accounts": "agy"}, 30)
    assert recent == [
        ["claude-personal", "claude", "agy"],
        ["claude-personal"],
        ["claude"],
        ["agy"],
    ]


def test_latest_shows_only_running_sessions_unless_others_are_shown(recent) -> None:
    hidden = picker.latest_rows(LATEST | {"others": "hidden"}, 30)
    assert [r.split("\t")[0] for r in hidden] == ["claude:w1"]


def test_latest_starts_with_only_running_sessions_and_alt_comma_shows_others() -> None:
    args = picker.app(here=None).fzf_args()
    assert args[args.index("--footer") + 1] == "p w g"
    assert bound(args)["alt-,"].endswith("_toggle others)")


def test_latest_account_keys_are_those_of_search() -> None:
    keys = bound(picker.app(here=None).fzf_args())
    assert keys["alt-p"].endswith("_toggle accounts personal)")
    assert keys["alt-w"].endswith("_toggle accounts work)")
    assert keys["alt-g"].endswith("_toggle accounts agy)")
    assert keys["alt-a"].endswith("_toggle accounts both)")


def test_latest_closes_and_transfers_then_reloads() -> None:
    app = picker.app(here=None)
    keys = bound(app.fzf_args())
    assert f"{SESSIONS} close {{2}}" in keys["alt-x"]
    assert f"{SESSIONS} transfer {{2}}" in keys["alt-t"]
    assert keys["alt-x"].endswith(app.reload_action())
    assert keys["alt-t"].endswith(app.reload_action())


def test_the_index_is_brought_up_to_date_once_as_it_starts() -> None:
    assert picker.app(here=None)._background == [f"{SESSIONS} sync -q"]


def test_previews_are_rendered_by_mdcat() -> None:
    assert "--styled" in picker.preview_args("claude:w1@a1", "x")
    assert "--styled" in picker.preview_args("claude:w1", "")
    args = picker.app(here=None).fzf_args()
    assert "--styled" in args[args.index("--preview") + 1]


def test_the_latest_preview_lists_the_tool_calls() -> None:
    """A session in the middle of a turn is mostly running tools, which prose alone hides."""
    args = picker.app(here=None).fzf_args()
    assert "--calls" in args[args.index("--preview") + 1]


def test_an_idle_session_stands_out_from_a_busy_one(
    recent, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(agents: list[str], n: int, running_only: bool = False) -> list[latest.Latest]:
        return [
            found("claude:w1", "claude", running="idle"),
            found("claude:w2", "claude", running="busy"),
        ]

    monkeypatch.setattr(picker.latest, "latest", read)
    idle, busy = (r.split("\t")[-1] for r in picker.latest_rows(LATEST, 30))
    assert f"{picker.YELLOW}● idle" in idle
    assert f"{picker.GREEN}● busy" in busy


def test_latest_refreshes_when_asked_and_not_by_itself() -> None:
    """Nothing runs in the background; ctrl-r, and switching to the picker's window, refresh it."""
    app = picker.app(here=None)
    assert app.refresh_every is None
    assert bound(app.fzf_args())["ctrl-r"] == app.reload_action()


def test_latest_restarts_when_its_code_or_fzfuis_changes() -> None:
    watched = picker.app(here=None).restart_when_changed
    assert Path(picker.__file__).parent in watched
    assert Path(fzfui.__file__).parent in watched


# --- rows as aligned columns -----------------------------------------------------


def test_latest_rows_align_title_status_and_text(recent) -> None:
    found = picker.latest_rows(LATEST, 30)
    plain = [PLAIN.sub("", r.split("\t")[-1]) for r in found]
    assert (
        len({p.index("It reconciles") if "It reconciles" in p else p.index("done") for p in plain})
        == 1
    )


def test_search_rows_align_the_matching_text(conn) -> None:
    found = picker.rows(conn, "worktrees", STATE, query.Filters(), 50, running={})
    shown = [PLAIN.sub("", r.split("\t")[-1]) for r in found]
    assert shown[0].index("It reconciles") == shown[1].index("search worktrees")


def test_latest_rows_give_each_project_its_color_and_search_rows_show_it(conn, recent) -> None:
    light = [colors.escape(c) for c in colors.PALETTES["light"]]
    assert light[0] + "wormhole" in picker.latest_rows(LATEST, 30)[0]
    found = picker.rows(conn, "", STATE, query.Filters(), 50, running={})
    shown = [r.split("\t")[-1] for r in found]
    assert light[0] + "wormhole" in shown[0]
    assert not any(c + "agent-tools" in shown[1] for c in light)


def test_search_rows_say_whether_the_session_is_running(conn) -> None:
    found = picker.rows(
        conn, "worktrees", STATE, query.Filters(), 50, running={"claude:w1": "idle"}
    )
    shown = [PLAIN.sub("", r.split("\t")[-1]) for r in found]
    assert "● idle" in shown[0] and "●" not in shown[1]


def test_the_preview_takes_most_of_the_screen() -> None:
    for app in (picker.app(here=None), picker.app(here=None)):
        args = app.fzf_args()
        assert args[args.index("--preview-window") + 1].startswith("up,70%")


# --- sending a message from the list of latest sessions--------------------------------


def test_enter_sends_the_message_when_writing_one_and_resumes_otherwise() -> None:
    enter = bound(picker.app(here=None).fzf_args())["enter"]
    assert f"{SESSIONS} send \\{{2}} \\{{q}}" in enter
    assert "refresh-preview" in enter
    assert "execute-silent(curl -sf -X POST \\{4})" in enter
    assert f"execute({SESSIONS} resume \\{{2}} || read -rsn1)" in enter


def test_esc_while_writing_a_message_goes_back_to_filtering() -> None:
    esc = bound(picker.app(here=None).fzf_args())["esc"]
    assert "enable-search" in esc and "abort" in esc


def test_a_message_reaches_send_as_one_argument() -> None:
    """fzf fills placeholders into a transform command before running it, quoted for the shell.

    Inside the echoed action those quotes would end the action's own, and the
    message would be split into words. Escaped, they are filled in when fzf
    runs the echoed action.
    """
    enter = bound(picker.app(here=None).fzf_args())["enter"]
    echoed = re.findall(r"echo '([^']*)'", enter)
    assert echoed
    assert all(re.search(r"(?<!\\)\{[^}]*\}", action) is None for action in echoed)
    assert any("\\{q}" in action for action in echoed)


def test_a_row_says_whether_its_session_is_running(recent, conn) -> None:
    assert [r.split("\t")[2] for r in picker.latest_rows(LATEST, 30)] == ["running", ""]
    found = picker.rows(
        conn, "worktrees", STATE, query.Filters(), 50, running={"claude:w1": "busy"}
    )
    assert [r.split("\t")[2] for r in found] == ["running", ""]


def test_alt_s_on_a_running_session_goes_to_it_rather_than_writing_a_message() -> None:
    app = picker.app(here=None)
    alt_s = bound(app.fzf_args())["alt-s"]
    assert f"$FZF_PROMPT == {shlex.quote(app.search_prompt)} ]]; then echo ignore;" in alt_s
    assert "elif [[ {3} != running ]]" in alt_s
    assert f"change-prompt({picker.SEND_PROMPT})" in alt_s
    assert "execute-silent(curl -sf -X POST \\{4})" in alt_s


def test_a_latest_row_carries_the_request_that_goes_to_its_session(recent) -> None:
    rows = [r.split("\t") for r in picker.latest_rows(LATEST, 30)]
    assert [r[3] for r in rows] == ["go claude:w1", "go claude-personal:p1"]
