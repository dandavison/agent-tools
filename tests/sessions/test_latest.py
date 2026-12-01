"""The sessions most recently active in each account, read from the transcripts on every request.

The index is not consulted for what is shown: a sync takes seconds, and the
session being looked at is usually one still being written to.
"""

import os
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson
import pytest
from conftest import assistant, text_block, tool_use, user

from agent_sessions import cli, db, index, latest, web, wormhole
from agent_sessions.models import Running
from agent_sessions.sources.agy import AgySource
from agent_sessions.sources.claude import ClaudeSource, encode


def native(n: int) -> str:
    return f"{n:08d}-0000-0000-0000-000000000000"


def write(root: Path, cwd: Path, n: int, said: str, answer: str, at: int) -> Path:
    """A transcript of one exchange whose messages are stamped `at`, last modified then too."""
    path = root / encode(str(cwd)) / f"{native(n)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    kw: dict[str, Any] = {"sessionId": native(n), "cwd": str(cwd), "timestamp": stamp(at)}
    records = [
        user("u1", None, said, **kw),
        assistant("a1", "u1", [tool_use("Bash")], **kw),
        assistant("a2", "a1", [text_block(answer)], request_id="req_2", **kw),
    ]
    path.write_bytes(b"\n".join(orjson.dumps(r) for r in records))
    os.utime(path, (at, at))
    return path


def stamp(at: int) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture
def accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Seven work sessions and one personal one, none of them indexed."""
    cwd = tmp_path / "src" / "wormhole"
    cwd.mkdir(parents=True)
    work, personal = tmp_path / "work" / "projects", tmp_path / "personal" / "projects"
    for n in range(7):
        write(work, cwd, n, f"work question {n}", f"work answer {n}", 1_785_000_000 + n)
    write(personal, cwd, 100, "personal question", "personal answer", 1_785_000_050)

    monkeypatch.setitem(index.SOURCES, "claude", ClaudeSource(work, "claude"))
    monkeypatch.setitem(index.SOURCES, "claude-personal", ClaudeSource(personal, "claude-personal"))
    monkeypatch.setitem(index.SOURCES, "agy", AgySource(tmp_path / "agy", "agy"))
    for source in index.SOURCES.values():
        monkeypatch.setattr(source, "live", dict)
    monkeypatch.setattr(
        wormhole, "worktrees", lambda: [wormhole.Worktree("wormhole", str(cwd), repo="wormhole")]
    )
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "index.db")
    return {"work": work, "personal": personal, "cwd": cwd}


def test_the_page_shows_the_five_most_recently_active_work_sessions_newest_first(
    accounts: dict[str, Path],
) -> None:
    body = web.handle("/latest").body
    shown = [n for n in range(7) if f"claude:{native(n)}" in body]
    assert shown == [2, 3, 4, 5, 6]
    assert body.index("work question 6") < body.index("work question 2")
    assert "personal question" not in body


def test_recency_is_when_the_last_message_was_sent_not_when_the_file_was_last_written(
    accounts: dict[str, Path],
) -> None:
    """Claude appends records with no timestamp, such as the title, to sessions long finished."""
    path = accounts["work"] / encode(str(accounts["cwd"])) / f"{native(0)}.jsonl"
    with path.open("ab") as f:
        f.write(b"\n" + orjson.dumps({"type": "mode", "mode": "x", "sessionId": native(0)}))
    os.utime(path, (1_785_000_100, 1_785_000_100))
    body = web.handle("/latest").body
    assert f"claude:{native(0)}" not in body


def test_each_session_starts_folded_with_its_metadata_in_view(
    accounts: dict[str, Path],
) -> None:
    body = web.handle("/latest").body
    card = body.split("<li class=card>")[1]
    folded = card.index("<details class=tail>")
    assert card.index(f"/resume/claude:{native(6)}") < folded
    assert card.index("wormhole") < folded
    assert card.index("work answer 6") > folded


def test_the_personal_tab_shows_personal_sessions(accounts: dict[str, Path]) -> None:
    body = web.handle("/latest", "account=personal").body
    assert "personal question" in body
    assert "work question" not in body


def test_the_page_offers_both_tabs(accounts: dict[str, Path]) -> None:
    body = web.handle("/latest").body
    assert "/latest?account=work" in body
    assert "/latest?account=personal" in body


def test_each_session_has_a_terminal_link(accounts: dict[str, Path]) -> None:
    body = web.handle("/latest").body
    assert f"/resume/claude:{native(6)}" in body


def test_each_session_shows_the_end_of_its_transcript(accounts: dict[str, Path]) -> None:
    body = web.handle("/latest").body
    assert "work answer 6" in body
    assert "Bash" in body


def test_a_refresh_shows_what_was_written_since_the_last_request(
    accounts: dict[str, Path],
) -> None:
    web.handle("/latest")
    write(accounts["work"], accounts["cwd"], 6, "work question 6", "a newer answer", 1_785_000_100)
    assert "a newer answer" in web.handle("/latest").body


def test_a_running_session_says_so(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        index.SOURCES["claude"], "live", lambda: {native(6): Running(pid=42, status="busy")}
    )
    assert "busy" in web.handle("/latest").body


def test_an_unknown_account_is_a_404(accounts: dict[str, Path]) -> None:
    assert web.handle("/latest", "account=nobody").status == 404


def test_a_session_not_yet_indexed_can_be_resumed_from_the_page(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(wormhole, "run", lambda **kw: calls.append(kw))
    response = web.handle(f"/resume/claude:{native(6)}")
    assert response.status == 303
    assert calls[0]["command"].endswith(f"claude -r {native(6)}")


def test_the_command_lists_the_latest_sessions_of_every_account(
    accounts: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run(["latest", "--json"]) == 0
    shown = [r["id"] for r in orjson.loads(capsys.readouterr().out)]
    assert shown == [f"claude-personal:{native(100)}"] + [
        f"claude:{native(n)}" for n in (6, 5, 4, 3)
    ]


def test_the_command_can_be_limited_to_one_account(
    accounts: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run(["latest", "--account", "personal", "--json"]) == 0
    rows = orjson.loads(capsys.readouterr().out)
    assert [r["id"] for r in rows] == [f"claude-personal:{native(100)}"]
    assert rows[0]["last"] == "personal answer"
    assert rows[0]["project"] == "wormhole"


def test_a_running_session_offers_close_and_not_transfer(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        index.SOURCES["claude"], "live", lambda: {native(6): Running(pid=42, status="idle")}
    )
    card = web.handle("/latest").body.split("<li class=card>")[1]
    assert f"action='/close/claude:{native(6)}'" in card
    assert "/transfer/" not in card


def test_a_session_not_running_offers_transfer_to_the_other_account(
    accounts: dict[str, Path],
) -> None:
    card = web.handle("/latest").body.split("<li class=card>")[1]
    assert f"action='/transfer/claude:{native(6)}'" in card
    assert "personal" in card
    assert "/close/" not in card


def test_closing_and_transferring_are_posts_not_links(accounts: dict[str, Path]) -> None:
    assert web.handle(f"/close/claude:{native(6)}").status == 405
    assert web.handle(f"/transfer/claude:{native(6)}").status == 405


def test_the_close_button_closes_and_says_so(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []
    monkeypatch.setattr(web.operations, "close", lambda conn, id: closed.append(id) or "Closed.")
    response = web.handle(f"/close/claude:{native(6)}", method="POST")
    assert closed == [f"claude:{native(6)}"]
    assert response.status == 303
    assert response.location.startswith("/latest?account=work&")


def test_a_refused_transfer_is_reported_on_the_page(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(conn: object, id: str) -> str:
        raise web.operations.Refused("Nothing has been changed.")

    monkeypatch.setattr(web.operations, "transfer", refuse)
    response = web.handle(f"/transfer/claude:{native(6)}", method="POST")
    assert response.status == 303
    assert "Nothing+has+been+changed" in response.location
    assert (
        "Nothing has been changed" in web.handle("/latest", response.location.split("?", 1)[1]).body
    )


def test_the_commands_report_a_refusal_as_an_error(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(conn: object, id: str) -> str:
        raise web.operations.Refused("Nothing has been changed.")

    monkeypatch.setattr(web.operations, "transfer", refuse)
    monkeypatch.setattr(web.operations, "close", refuse)
    assert cli.run(["transfer", f"claude:{native(6)}"]) == cli.EXIT_USAGE
    assert cli.run(["close", f"claude:{native(6)}"]) == cli.EXIT_USAGE
    assert "Nothing has been changed" in capsys.readouterr().err


# --- reading a session the index has not seen, without syncing ---------------


@pytest.fixture
def no_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("synced")

    monkeypatch.setattr(index, "sync", refuse)


def test_cat_of_a_session_not_yet_indexed_reads_its_transcript_without_syncing(
    accounts: dict[str, Path], no_sync: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run(["cat", f"claude:{native(6)}", "--last"]) == 0
    assert "work answer 6" in capsys.readouterr().out


def test_cat_of_a_session_not_yet_indexed_takes_a_prefix(
    accounts: dict[str, Path], no_sync: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run(["cat", "00000100", "--last"]) == 0
    assert "personal answer" in capsys.readouterr().out


# --- one sync at a time --------------------------------------------------------


@pytest.fixture
def syncing(accounts: dict[str, Path]):
    """Another sync holding the lock."""
    with index.sync_lock(wait=False):
        yield


def test_a_sync_while_another_runs_is_skipped_and_says_so(
    syncing: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run(["sync"]) == 0
    assert "already running" in capsys.readouterr().err
    assert db.indexed_paths(db.connect()) == set()


def test_a_sync_that_must_not_wait_is_refused_while_another_runs(syncing: None) -> None:
    with pytest.raises(index.Busy):
        index.sync(db.connect(), wait=False)


def test_the_lock_is_released_when_a_sync_ends(accounts: dict[str, Path]) -> None:
    index.sync(db.connect(), wait=False)
    index.sync(db.connect(), wait=False)


# --- sending a message --------------------------------------------------------


def test_sending_to_a_session_not_running_resumes_it_with_the_message(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(wormhole, "run", lambda **kw: calls.append(kw))
    assert cli.run(["send", f"claude:{native(6)}", "hello there"]) == 0
    assert calls[0]["command"].endswith(shlex.join(["claude", "-r", native(6), "hello there"]))


def test_a_running_session_is_not_sent_to(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """There is no supported way to put a message into a running session as me."""
    monkeypatch.setattr(
        index.SOURCES["claude"], "live", lambda: {native(6): Running(pid=42, status="idle")}
    )
    calls: list[dict] = []
    monkeypatch.setattr(wormhole, "run", lambda **kw: calls.append(kw))
    assert cli.run(["send", f"claude:{native(6)}", "hi"]) == cli.EXIT_USAGE
    assert "running" in capsys.readouterr().err
    assert calls == []


def test_running_only_finds_a_running_session_however_long_ago_it_was_active(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle session can sit for days behind many that have since finished."""
    monkeypatch.setattr(
        index.SOURCES["claude"], "live", lambda: {native(0): Running(pid=42, status="idle")}
    )
    found = latest.latest(["claude"], 3, running_only=True)
    assert [f.session["native_id"] for f in found] == [native(0)]
    assert found[0].running == "idle"
