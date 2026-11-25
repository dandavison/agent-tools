"""The CLI is the product, and its job is to cost an agent as few calls as possible."""

import os
import re
import shlex
from pathlib import Path

import orjson
import pytest
from conftest import SESSION, assistant, last_prompt, text_block, tool_result, tool_use, user

from agent_sessions import cli, db, query
from agent_sessions.contexts import ContextSource
from agent_sessions.models import Node, Session
from agent_sessions.resume import Resumed
from agent_sessions.sources import claude

ID = "claude:7e90a7c6-ce43-4dfd-9d7c-8eb01ac7ccf2"


@pytest.fixture
def indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "index.db"
    conn = db.connect(path)
    db.write_session(
        conn,
        Session(
            id=ID,
            agent="claude",
            native_id=ID.split(":")[1],
            path="/t/a.jsonl",
            project="wormhole",
            title="why is conform relocating worktrees",
            ended_at=1_785_000_000,
            n_user_turns=1,
        ),
    )
    db.write_nodes(
        conn,
        [
            Node(ID, "u1", None, 0, "user", 1, "why is conform relocating worktrees"),
            Node(
                ID,
                "a1",
                "u1",
                1,
                "assistant",
                2,
                "Because it reconciles submodules.",
                context_tokens=1000,
            ),
        ],
    )
    db.reindex_fts(conn)
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    return path


@pytest.fixture(autouse=True)
def nowhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run from no project, so a search is not scoped to whatever repo the tests run in."""
    monkeypatch.setattr(cli.wormhole, "project_at", lambda path: None)


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]):
    """Drive the real entry point, so exit codes are part of what is tested."""

    def invoke(*args: str) -> tuple[int, str, str]:
        capsys.readouterr()
        code = cli.run(list(args))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return invoke


# --- nothing tells the agent to sync ---------------------------------------


@pytest.mark.parametrize(
    "args",
    [("search", "relocating"), ("ls",), ("show", ID), ("tree", ID), ("status",)],
)
def test_no_command_suggests_syncing(indexed: Path, run, args: tuple[str, ...]) -> None:
    """Syncing is the user's call. Suggesting it costs the agent a tool call."""
    _, out, err = run(*args)
    assert "agent sessions sync" not in out + err


def test_status_still_reports_staleness_as_a_fact(indexed: Path, run) -> None:
    _, out, _ = run("status")
    assert "changed_since" in out


# --- every result names the next command, ready to run ---------------------


@pytest.mark.parametrize("args", [("search", "relocating"), ("ls",)])
def test_finding_something_names_the_next_command(
    indexed: Path, run, args: tuple[str, ...]
) -> None:
    _, _, err = run(*args)
    assert f"Next: agent sessions show {ID} --turns" in err


def test_show_names_what_comes_after_it(indexed: Path, run) -> None:
    _, _, err = run("show", ID)
    assert f"agent sessions cat {ID}@u1 --tools" in err


def test_the_next_command_carries_a_real_id_not_a_placeholder(indexed: Path, run) -> None:
    """An agent can run a worked example; it cannot run a placeholder."""
    _, _, err = run("search", "relocating")
    assert "<id>" not in err
    assert ID in err


def test_the_next_command_is_one_this_tool_accepts(indexed: Path, run) -> None:
    """Follow the hint literally and it must work."""
    _, _, err = run("search", "relocating")
    suggested = err.split("Next: agent sessions ")[1].split("   (")[0].split()
    code, out, _ = run(*suggested)
    assert code == 0
    assert "relocating" in out


def test_other_verbs_are_named_without_repeating_the_id(indexed: Path, run) -> None:
    _, _, err = run("search", "relocating")
    assert "(also: cat --tools, tree, resume)" in err
    assert err.count(ID) == 1


# --- hints stay off stdout -------------------------------------------------


def test_hints_never_pollute_the_data(indexed: Path, run) -> None:
    _, out, err = run("search", "relocating")
    assert "Next:" in err
    assert "Next:" not in out


def test_quiet_emits_ids_alone(indexed: Path, run) -> None:
    _, out, _ = run("search", "relocating", "-q")
    assert out.strip() == ID


def test_nothing_found_exits_one(indexed: Path, run) -> None:
    code, _, err = run("search", "kangaroo")
    assert code == cli.EXIT_NO_RESULTS
    assert "Next:" not in err


# --- read commands do no filesystem sweep ----------------------------------


def test_reads_do_not_stat_the_corpus(indexed: Path, run, monkeypatch: pytest.MonkeyPatch) -> None:
    """Staleness cost 5x the query it decorated, for advice we no longer give."""

    def fail(*args: object, **kwargs: object) -> int:
        raise AssertionError("a read command swept the filesystem")

    monkeypatch.setattr(cli.index, "stale", fail)
    assert run("search", "relocating")[0] == 0
    assert run("ls")[0] == 0
    assert run("show", ID)[0] == 0


def test_status_is_where_staleness_belongs(
    indexed: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.index, "stale", lambda conn: 7)
    _, out, _ = run("status")
    assert "7" in out


# --- ids round-trip --------------------------------------------------------


def test_a_prefix_is_accepted_everywhere(indexed: Path, run) -> None:
    for command in ("show", "tree"):
        assert run(command, "7e90a7c6")[0] == 0


def test_turns_carry_the_point_to_resume_at(indexed: Path, run) -> None:
    """A turn is only addressable if its uuid is printed next to it."""
    _, out, _ = run("show", ID, "--turns")
    assert "u1" in out


def test_the_shape_names_the_point_each_stretch_ends_at(indexed: Path, run) -> None:
    _, out, _ = run("tree", ID)
    assert "a1" in out


def test_resuming_at_a_point_that_does_not_exist_is_a_usage_error(indexed: Path, run) -> None:
    code, _, err = run("resume", f"{ID}@nope")
    assert code == cli.EXIT_USAGE
    assert "nope" in err


def test_resuming_remotely_says_where_the_session_went(
    indexed: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing opens on this machine, so the hint is the whole answer."""
    monkeypatch.setattr(
        cli,
        "resume_session",
        lambda session, fork=False, at="", remote=False: Resumed(
            id=session["id"],
            project="wormhole",
            forked=False,
            was_running="",
            remote_home="https://claude.ai/code" if remote else "",
        ),
    )
    code, _, err = run("resume", ID, "--remote")
    assert code == 0
    assert "https://claude.ai/code" in err


def test_query_filters_reach_the_index(indexed: Path, run) -> None:
    assert run("search", "relocating", "-p", "wormhole")[0] == 0
    assert run("search", "relocating", "-p", "temporal")[0] == cli.EXIT_NO_RESULTS


def test_search_covers_every_project_by_default(
    indexed: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.wormhole, "project_at", lambda path: "temporal")
    assert run("search", "relocating")[0] == 0


def test_search_here_limits_to_the_project_run_in(
    indexed: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.wormhole, "project_at", lambda path: "temporal")
    assert run("search", "relocating", "--here")[0] == cli.EXIT_NO_RESULTS


def test_a_project_given_overrides_the_one_run_in(
    indexed: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.wormhole, "project_at", lambda path: "temporal")
    assert run("search", "relocating", "-p", "wormhole")[0] == 0


def test_search_matches_part_of_a_word(indexed: Path, run) -> None:
    assert run("search", "relocat")[0] == 0


def test_search_words_is_stemmed_word_search(indexed: Path, run) -> None:
    assert run("search", "relocate", "--words")[0] == 0
    assert run("search", "relocat", "--words")[0] == cli.EXIT_NO_RESULTS


def test_search_turns_gives_each_turn_with_the_point_to_resume_at(indexed: Path, run) -> None:
    _, out, _ = run("search", "reconciles", "--turns", "-q")
    assert out.split() == [f"{ID}@a1"]


def test_search_turns_rows_carry_the_turn_and_the_matching_text(indexed: Path, run) -> None:
    _, out, _ = run("search", "reconciles", "--turns", "--json")
    [row] = orjson.loads(out)
    assert row["id"] == ID
    assert row["at"] == f"{ID}@a1"
    assert "reconciles" in row["snippet"]


def test_search_without_a_query_outside_a_terminal_is_a_usage_error(indexed: Path, run) -> None:
    assert run("search")[0] == cli.EXIT_USAGE


@pytest.fixture
def picked(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """At a terminal, with the picker recording how it was started instead of starting."""
    calls: list[dict] = []
    monkeypatch.setattr(cli, "_at_terminal", lambda: True)
    monkeypatch.setattr(cli.picker, "run", lambda **kw: calls.append(kw) or 0)
    return calls


def test_search_at_a_terminal_opens_the_picker(indexed: Path, run, picked: list[dict]) -> None:
    assert run("search")[0] == 0
    assert picked[0]["initial_query"] == ""


def test_the_query_given_is_where_the_picker_starts(indexed: Path, run, picked: list[dict]) -> None:
    run("search", "relocating", "--words")
    assert picked[0]["initial_query"] == "relocating"
    assert picked[0]["words"] is True


def test_the_picker_starts_with_every_project_and_knows_the_one_run_in(
    indexed: Path, run, picked: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.wormhole, "project_at", lambda path: "temporal")
    run("search")
    run("search", "--here")
    assert [(c["here"], c["here_only"]) for c in picked] == [
        ("temporal", False),
        ("temporal", True),
    ]


@pytest.fixture
def picked_latest(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(cli, "_at_terminal", lambda: True)
    monkeypatch.setattr(cli.picker, "run_latest", lambda **kw: calls.append(kw) or 0)
    return calls


def test_latest_at_a_terminal_opens_the_picker(run, picked_latest: list[dict]) -> None:
    assert run("latest")[0] == 0
    assert run("latest", "--account", "work")[0] == 0
    assert [c["agent"] for c in picked_latest] == [None, "claude"]


def test_latest_asked_for_a_format_lists_rather_than_picks(
    run, picked_latest: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.latest, "latest", lambda agents, n: [])
    run("latest", "--json")
    assert picked_latest == []


def test_asking_for_a_format_lists_rather_than_picks(
    indexed: Path, run, picked: list[dict]
) -> None:
    assert run("search", "relocating", "--json")[0] == 0
    assert picked == []


def test_a_malformed_duration_is_a_usage_error(indexed: Path, run) -> None:
    code, _, err = run("ls", "--since", "2y")
    assert code == cli.EXIT_USAGE
    assert "2y" in err


def test_sorts_are_offered_by_name(indexed: Path, run) -> None:
    for sort in query.SORTS:
        assert run("ls", "--sort", sort)[0] == 0


def test_status_counts_sessions_not_the_tool(indexed: Path, run) -> None:
    """The row is a count of sessions; naming it after the command reads as nonsense."""
    _, out, _ = run("status")
    assert "sessions " in out
    assert "agent sessions " not in out


# --- one turn, rather than the whole session -------------------------------


def _transcribe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, records: list) -> str:
    """A session whose transcript is really on disk, which is what `cat` reads, and indexed."""
    project = tmp_path / "-Users-dan-src-wormhole"
    project.mkdir()
    path = project / f"{SESSION}.jsonl"
    path.write_bytes(b"".join(orjson.dumps(r) + b"\n" for r in records))
    delta = claude.parse(path, records)
    assert delta is not None

    index_path = tmp_path / "index.db"
    conn = db.connect(index_path)
    db.write_session(conn, delta.session)
    db.write_nodes(conn, delta.nodes)
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", index_path)
    return delta.session.id


@pytest.fixture
def transcribed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    return _transcribe(
        tmp_path,
        monkeypatch,
        [
            user("u1", None, "first question"),
            assistant("a1", "u1", [text_block("first answer")], "req_1"),
            user("u2", "a1", "second question"),
            assistant("a2", "u2", [tool_use("Bash")], "req_2"),
            # Written mid-turn, as the real thing writes it: what the turn appends
            # next comes after it in the file and is not on the branch it names.
            last_prompt("a2"),
            tool_result("r2", "a2"),
            assistant("a3", "r2", [text_block("second answer")], "req_2"),
        ],
    )


@pytest.fixture
def rewound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A session rewound to after its first answer, and asked something else."""
    return _transcribe(
        tmp_path,
        monkeypatch,
        [
            user("u1", None, "first question"),
            assistant("a1", "u1", [text_block("first answer")], "req_1"),
            user("u2", "a1", "abandoned question"),
            assistant("a2", "u2", [text_block("abandoned answer")], "req_2"),
            user("u3", "a1", "live question"),
            assistant("a3", "u3", [text_block("live answer")], "req_3"),
            last_prompt("a3"),
        ],
    )


def test_cat_last_is_the_final_turn_alone(transcribed: str, run) -> None:
    _, out, _ = run("cat", transcribed, "--last")
    assert "second question" in out
    assert "second answer" in out
    assert "first question" not in out


def test_cat_at_a_point_is_the_turn_that_point_falls_in(transcribed: str, run) -> None:
    _, out, _ = run("cat", f"{transcribed}@u1")
    assert "first answer" in out
    assert "second answer" not in out


def test_cat_upto_a_point_is_everything_through_its_turn(transcribed: str, run) -> None:
    _, out, _ = run("cat", f"{transcribed}@u1", "--upto")
    assert "first question" in out
    assert "first answer" in out
    assert "second question" not in out


def test_cat_upto_a_later_point_keeps_the_turns_before_it(transcribed: str, run) -> None:
    _, out, _ = run("cat", f"{transcribed}@a3", "--upto")
    assert out.index("first answer") < out.index("second question") < out.index("second answer")


@pytest.mark.parametrize("args", [("--upto",), ("--upto", "--last"), ("--upto", "--whole")])
def test_cat_upto_needs_a_point_on_the_live_thread_alone(
    transcribed: str, run, args: tuple[str, ...]
) -> None:
    point = "" if args == ("--upto",) else "@u1"
    code, _, err = run("cat", f"{transcribed}{point}", *args)
    assert code == cli.EXIT_USAGE
    assert "--upto" in err


def test_cat_of_one_turn_still_holds_what_was_run(transcribed: str, run) -> None:
    _, out, _ = run("cat", transcribed, "--last", "--tools")
    assert "Bash" in out


def test_cat_calls_lists_what_was_run_without_its_output(transcribed: str, run) -> None:
    _, out, _ = run("cat", transcribed, "--last", "--calls")
    assert "- Bash: ls" in out and "```" not in out


@pytest.mark.parametrize("point", ["u2", "a2"])
def test_cat_at_a_point_on_an_abandoned_branch_is_its_turn_there(
    rewound: str, run, point: str
) -> None:
    code, out, _ = run("cat", f"{rewound}@{point}")
    assert code == 0
    assert "abandoned question" in out and "abandoned answer" in out
    assert "live" not in out
    assert "on a branch that was abandoned" in out


def test_cat_at_a_point_on_the_live_thread_says_nothing_of_branches(rewound: str, run) -> None:
    _, out, _ = run("cat", f"{rewound}@a3")
    assert "live answer" in out and "branch" not in out


def test_cat_cannot_be_asked_for_two_different_turns(transcribed: str, run) -> None:
    code, _, err = run("cat", f"{transcribed}@u1", "--last")
    assert code == cli.EXIT_USAGE
    assert "--last" in err


# --- a point is not a session, and the difference is checkable --------------


def test_a_point_handed_over_alone_says_where_it_lives(transcribed: str, run) -> None:
    """A longer prefix can never resolve it, so saying so sends you nowhere."""
    code, _, err = run("cat", "claude:u2")
    assert code == cli.EXIT_USAGE
    assert f"{transcribed}@u2" in err


def test_a_point_given_to_a_command_that_takes_none_says_so(transcribed: str, run) -> None:
    code, _, err = run("show", f"{transcribed}@u2")
    assert code == cli.EXIT_USAGE
    assert "not a point" in err
    assert transcribed in err


def test_a_session_that_really_is_missing_still_reads_that_way(transcribed: str, run) -> None:
    code, _, err = run("show", "claude:nosuchthing")
    assert code == cli.EXIT_USAGE
    assert "no single session matches" in err


def test_showing_turns_names_a_command_that_takes_one(transcribed: str, run) -> None:
    """The column of points is unusable until something says where they go."""
    _, _, err = run("show", transcribed, "--turns")
    suggested = err.split("Next: agent sessions ")[1].split("   (")[0].split()
    assert "@" in suggested[1]
    code, out, _ = run(*suggested)
    assert code == 0
    assert "second question" in out


@pytest.fixture
def sourced(indexed: Path) -> Path:
    conn = db.connect()
    db.write_context_sources(
        conn, [ContextSource(ID, "u1", "context", "issue:413#issuecomment-1", "moe-code-expert")]
    )
    conn.commit()
    return indexed


@pytest.mark.parametrize(
    "args",
    [
        ("ls", "--source", "issue:413"),
        ("search", "relocating", "--source", "issue:413"),
        ("ls", "--source", "issue:999", "--source", "issue:413", "--any-source"),
        ("ls", "--recipe", "moe-code-expert", "--source", "issue:413"),
    ],
)
def test_sessions_are_found_by_what_their_context_was_built_from(
    sourced: Path, run, args: tuple[str, ...]
) -> None:
    code, out, _ = run(*args)
    assert (code, ID in out) == (0, True)


@pytest.mark.parametrize(
    "args",
    [
        ("ls", "--source", "issue:999"),
        ("ls", "--source", "issue:999", "--source", "issue:413"),
        ("ls", "--recipe", "streams-implementer"),
    ],
)
def test_a_session_not_built_from_a_source_is_not_found_by_it(
    sourced: Path, run, args: tuple[str, ...]
) -> None:
    _, out, _ = run(*args)
    assert ID not in out


def test_cat_highlight_starts_near_the_match_and_marks_it(transcribed: str, run) -> None:
    _, out, _ = run("cat", transcribed, "--highlight", "SECOND answer")
    assert "\x1b[" in out
    lines = re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines()
    assert "lines above" in lines[0]
    assert any("second answer" in line for line in lines[:6])


def test_cat_highlight_of_a_turn_is_that_turn(transcribed: str, run) -> None:
    _, out, _ = run("cat", f"{transcribed}@u1", "--highlight", "answer")
    plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
    assert "first answer" in plain and "second" not in plain


# --- styled by mdcat -----------------------------------------------------------


@pytest.fixture
def mdcat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An mdcat that records its arguments and marks every line it renders."""
    bin = tmp_path / "bin"
    bin.mkdir()
    script = bin / "mdcat"
    script.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/args\nsed "s/^/MD /"\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin}:{os.environ['PATH']}")
    return tmp_path / "args"


def test_cat_styled_is_rendered_by_mdcat(transcribed: str, run, mdcat: Path) -> None:
    _, out, _ = run("cat", transcribed, "--last", "--styled")
    assert all(line.startswith("MD ") for line in out.splitlines())
    assert "second answer" in out


def test_cat_styled_fits_the_preview_it_is_shown_in(
    transcribed: str, run, mdcat: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FZF_PREVIEW_COLUMNS", "77")
    run("cat", transcribed, "--last", "--styled")
    assert "--columns 77" in mdcat.read_text()


def test_cat_styled_highlights_after_mdcat_has_rendered(transcribed: str, run, mdcat: Path) -> None:
    _, out, _ = run("cat", transcribed, "--styled", "--highlight", "second answer")
    marked = [line for line in out.splitlines() if "\x1b[7m" in line]
    assert marked and all(line.startswith("MD ") for line in marked)


def test_cat_styled_without_mdcat_is_plain_markdown_with_a_warning(
    transcribed: str, run, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    code, out, err = run("cat", transcribed, "--last", "--styled")
    assert code == 0
    assert "second answer" in out
    assert "mdcat" in err


# --- what a session was started from, and how to build it again -----------------

GIVEN = "claude:5d0c4a11-0000-4000-8000-000000000001"
RECIPE = "/log/recipes/moe-code-expert.toml"


def pasted(header: str, total: str) -> str:
    """A context as `agent with-input` pastes it."""
    return (
        f'<pasted_content id="ab12">\n# Context\n\n{header}'
        "| source | included | tokens |\n|-|-|-|\n"
        "| issue:413#issuecomment-6254016945 | raw | 2870 |\n"
        "| issue:413 exclude=issuecomment-6254016945 | raw | 56113 |\n"
        f"\nTotal: {total} tokens (estimated as characters / 2.6).\n\n## issue:413\n\nBody.\n\n"
        '</pasted_content id="ab12">\n\n--\n\nStart.'
    )


def given(indexed: Path, *texts: str) -> None:
    """A session whose user turns are these texts."""
    conn = db.connect(indexed)
    db.write_session(
        conn,
        Session(
            id=GIVEN,
            agent="claude",
            native_id=GIVEN.split(":")[1],
            path="/t/b.jsonl",
            project="log",
            title="streaming",
            ended_at=1_785_000_100,
            n_user_turns=len(texts),
        ),
    )
    db.write_nodes(
        conn,
        [
            Node(GIVEN, f"c{i}0000000", None, i, "user", i, text)
            for i, text in enumerate(texts, start=1)
        ],
    )
    conn.commit()
    conn.close()


def test_context_gives_the_sources_a_session_was_started_with(indexed: Path, run) -> None:
    given(indexed, pasted("Purpose: review.\n\n", "58983 / 250000"))
    code, out, _ = run("context", GIVEN, "--json")
    assert code == 0
    [context] = orjson.loads(out)["contexts"]
    assert context["at"] == "c1000000"
    assert (context["purpose"], context["budget"]) == ("review.", 250000)
    assert context["sources"] == [
        {"uri": "issue:413#issuecomment-6254016945", "tokens": 2870},
        {"uri": "issue:413 exclude=issuecomment-6254016945", "tokens": 56113},
    ]


def test_context_gives_the_command_that_builds_it_again(indexed: Path, run) -> None:
    given(indexed, pasted("Purpose: review the PR.\n\n", "58983 / 250000"))
    _, out, _ = run("context", GIVEN, "--json")
    [context] = orjson.loads(out)["contexts"]
    assert shlex.split(context["rebuild"]) == [
        "agent",
        "context",
        "--purpose",
        "review the PR.",
        "--budget",
        "250000",
        "issue:413#issuecomment-6254016945",
        "issue:413 exclude=issuecomment-6254016945",
    ]


def test_a_context_from_a_recipe_is_built_again_from_the_recipe(indexed: Path, run) -> None:
    header = f"Recipe: {RECIPE} @ 05948a1\n\nPurpose: review.\n\n"
    given(indexed, pasted(header, "58983 / 250000"))
    _, out, _ = run("context", GIVEN, "--json")
    [context] = orjson.loads(out)["contexts"]
    assert (context["recipe"], context["commit"]) == (RECIPE, "05948a1")
    assert context["rebuild"] == f"agent context {RECIPE}"


def test_context_without_purpose_or_budget_rebuilds_from_the_sources_alone(
    indexed: Path, run
) -> None:
    given(indexed, pasted("", "58983"))
    _, out, _ = run("context", GIVEN, "--json")
    [context] = orjson.loads(out)["contexts"]
    assert shlex.split(context["rebuild"]) == [
        "agent",
        "context",
        "issue:413#issuecomment-6254016945",
        "issue:413 exclude=issuecomment-6254016945",
    ]


def test_every_context_a_session_was_given_is_listed_in_order(indexed: Path, run) -> None:
    given(
        indexed,
        pasted("Purpose: first.\n\n", "58983"),
        "carry on",
        pasted("Purpose: second.\n\n", "58983"),
    )
    _, out, _ = run("context", GIVEN, "--json")
    contexts = orjson.loads(out)["contexts"]
    assert [(c["at"], c["purpose"]) for c in contexts] == [
        ("c1000000", "first."),
        ("c3000000", "second."),
    ]


def test_context_for_an_agent_has_every_source_and_the_rebuild_in_full(indexed: Path, run) -> None:
    given(indexed, pasted("Purpose: review.\n\n", "58983 / 250000"))
    code, out, err = run("context", GIVEN, "--format", "agent")
    assert code == 0
    assert "issue:413 exclude=issuecomment-6254016945\t56113" in out
    assert "agent context --purpose review. --budget 250000" in out
    assert "agent context" not in err


def test_quiet_context_gives_the_sources_alone(indexed: Path, run) -> None:
    given(indexed, pasted("Purpose: review.\n\n", "58983"))
    _, out, _ = run("context", GIVEN, "-q")
    assert out.splitlines() == [
        "issue:413#issuecomment-6254016945",
        "issue:413 exclude=issuecomment-6254016945",
    ]


def test_a_session_given_no_context_exits_one_and_says_so(indexed: Path, run) -> None:
    code, out, err = run("context", ID)
    assert (code, out) == (1, "")
    assert "agent context" in err
