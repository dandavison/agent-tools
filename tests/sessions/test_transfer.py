"""Moving a session between Claude accounts: all of it, or none of it."""

import os
from pathlib import Path

import orjson
import pytest
from conftest import assistant, text_block, user

from agent_sessions.sources import claude, claude_transfer
from agent_sessions.sources.claude_transfer import Refused

NATIVE = "7e90a7c6-ce43-4dfd-9d7c-8eb01ac7ccf2"
OTHER = "11111111-2222-3333-4444-555555555555"
CWD = "/Users/dan/src/wormhole"


def history_line(session: str, text: str, pasted: dict | None = None) -> bytes:
    return orjson.dumps(
        {"display": text, "pastedContents": pasted or {}, "project": CWD, "sessionId": session}
    )


@pytest.fixture
def accounts(tmp_path: Path) -> dict[str, Path]:
    """A work account holding the session, and an empty personal one."""
    work, personal = tmp_path / ".claude", tmp_path / ".claude-personal"
    project = work / "projects" / claude.encode(CWD)
    project.mkdir(parents=True)
    records = [user("u1", None, "why"), assistant("a1", "u1", [text_block("because")])]
    (project / f"{NATIVE}.jsonl").write_bytes(b"\n".join(orjson.dumps(r) for r in records))
    (project / NATIVE / "tool-results").mkdir(parents=True)
    (project / NATIVE / "tool-results" / "r1.txt").write_text("output")
    (work / "session-env" / NATIVE).mkdir(parents=True)
    (work / "paste-cache").mkdir()
    (work / "paste-cache" / "abc123.txt").write_text("pasted")
    pasted = {"1": {"id": 1, "type": "text", "contentHash": "abc123"}}
    (work / "history.jsonl").write_bytes(
        b"\n".join(
            [
                history_line(OTHER, "someone else's"),
                history_line(NATIVE, "why", pasted),
                history_line(OTHER, "someone else's again"),
            ]
        )
        + b"\n"
    )
    (work / "sessions").mkdir()
    (personal / "projects").mkdir(parents=True)
    (personal / "sessions").mkdir()
    (personal / "history.jsonl").write_bytes(history_line(OTHER, "personal") + b"\n")
    return {"work": work, "personal": personal, "backups": tmp_path / "backups"}


def tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else b"<dir>"
        for p in sorted(root.rglob("*"))
    }


def transfer(accounts: dict[str, Path]) -> Path:
    return claude_transfer.transfer(
        NATIVE, accounts["work"], accounts["personal"], accounts["backups"]
    )


def test_the_transcript_and_what_sits_beside_it_move(accounts: dict[str, Path]) -> None:
    moved = transfer(accounts)
    project = accounts["personal"] / "projects" / claude.encode(CWD)
    assert moved == project / f"{NATIVE}.jsonl"
    assert moved.exists()
    assert (project / NATIVE / "tool-results" / "r1.txt").read_text() == "output"
    assert (accounts["personal"] / "session-env" / NATIVE).is_dir()
    assert not (accounts["work"] / "projects" / claude.encode(CWD) / f"{NATIVE}.jsonl").exists()
    assert not (accounts["work"] / "projects" / claude.encode(CWD) / NATIVE).exists()
    assert not (accounts["work"] / "session-env" / NATIVE).exists()


def test_its_prompts_move_and_no_one_elses_do(accounts: dict[str, Path]) -> None:
    transfer(accounts)
    work = (accounts["work"] / "history.jsonl").read_bytes()
    personal = (accounts["personal"] / "history.jsonl").read_bytes()
    assert NATIVE.encode() not in work
    assert work.count(OTHER.encode()) == 2
    assert NATIVE.encode() in personal
    assert b"personal" in personal


def test_what_its_prompts_pasted_is_copied(accounts: dict[str, Path]) -> None:
    transfer(accounts)
    assert (accounts["personal"] / "paste-cache" / "abc123.txt").read_text() == "pasted"
    assert (accounts["work"] / "paste-cache" / "abc123.txt").exists()


def test_a_backup_is_kept(accounts: dict[str, Path]) -> None:
    transfer(accounts)
    assert list(accounts["backups"].rglob(f"{NATIVE}.jsonl"))


def unchanged(accounts: dict[str, Path], attempt) -> str:
    """Run something that must refuse, and check both accounts are exactly as they were."""
    before = tree(accounts["work"]), tree(accounts["personal"])
    with pytest.raises(Refused) as refused:
        attempt()
    assert (tree(accounts["work"]), tree(accounts["personal"])) == before
    return str(refused.value)


def test_a_running_session_is_refused(accounts: dict[str, Path]) -> None:
    (accounts["work"] / "sessions" / "1.json").write_bytes(
        orjson.dumps({"pid": os.getpid(), "sessionId": NATIVE})
    )
    assert "running" in unchanged(accounts, lambda: transfer(accounts))


def test_state_it_does_not_know_how_to_move_is_refused(accounts: dict[str, Path]) -> None:
    (accounts["work"] / "file-history" / NATIVE).mkdir(parents=True)
    message = unchanged(accounts, lambda: transfer(accounts))
    assert "file-history" in message


def test_a_mention_of_the_session_somewhere_unknown_is_refused(accounts: dict[str, Path]) -> None:
    (accounts["work"] / "jobs" / "j1").mkdir(parents=True)
    (accounts["work"] / "jobs" / "j1" / "state.json").write_text(f'{{"session": "{NATIVE}"}}')
    assert "jobs" in unchanged(accounts, lambda: transfer(accounts))


def test_a_session_already_in_the_other_account_is_refused(accounts: dict[str, Path]) -> None:
    elsewhere = accounts["personal"] / "projects" / "-tmp"
    elsewhere.mkdir()
    (elsewhere / f"{NATIVE}.jsonl").write_text("")
    assert "already" in unchanged(accounts, lambda: transfer(accounts))


def test_a_failure_part_way_through_puts_everything_back(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.replace
    calls = []

    def flaky(src: Path, dst: Path) -> None:
        calls.append(src)
        if len(calls) == 3:
            raise OSError("disk on fire")
        real(src, dst)

    monkeypatch.setattr(claude_transfer.os, "replace", flaky)
    assert "disk on fire" in unchanged(accounts, lambda: transfer(accounts))


def test_a_failure_writing_the_other_accounts_history_puts_everything_back(
    accounts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("history unwritable")

    monkeypatch.setattr(claude_transfer, "_append", broken)
    assert "history unwritable" in unchanged(accounts, lambda: transfer(accounts))
