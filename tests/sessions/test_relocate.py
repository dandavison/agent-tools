"""Moving the sessions had in a directory along with the directory.

Every agent finds a session by the absolute path it was had in, so after a
directory moves, an agent started in the new place sees none of them unless
each mention of the old path is rewritten and each directory named after it is
renamed.
"""

import os
from pathlib import Path

import orjson
import pytest
from conftest import assistant, text_block, user

from agent_sessions import relocate
from agent_sessions.sources import claude

NATIVE = "7e90a7c6-ce43-4dfd-9d7c-8eb01ac7ccf2"
OLD = "/Users/dan/src/gitu"
NEW = "/Users/dan/src/delta-tui"
OLD_TASK = "/Users/dan/worktrees/gitu/pr/gitu"
NEW_TASK = "/Users/dan/worktrees/delta-tui/pr/delta-tui"
MOVES = [(OLD, NEW), (OLD_TASK, NEW_TASK)]
MTIME = 1_700_000_000


def transcript(projects: Path, cwd: str, text: str = "look at src/main.rs") -> Path:
    path = projects / claude.encode(cwd) / f"{NATIVE}.jsonl"
    path.parent.mkdir(parents=True)
    records = [
        user("u1", None, text, cwd=cwd),
        assistant("a1", "u1", [text_block(f"Read {cwd}/src/main.rs")], cwd=cwd),
    ]
    path.write_bytes(b"".join(orjson.dumps(r) + b"\n" for r in records))
    os.utime(path, (MTIME, MTIME))
    return path


def records(path: Path) -> list[dict]:
    return [orjson.loads(line) for line in path.read_bytes().splitlines()]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path


def test_a_claude_session_moves_to_the_directory_claude_looks_in(home: Path) -> None:
    projects = home / ".claude-personal" / "projects"
    transcript(projects, OLD)
    relocate.relocate(MOVES, home)
    assert not (projects / claude.encode(OLD)).exists()
    moved = projects / claude.encode(NEW) / f"{NATIVE}.jsonl"
    assert [r["cwd"] for r in records(moved)] == [NEW, NEW]


def test_a_task_session_moves_with_its_worktree(home: Path) -> None:
    projects = home / ".claude" / "projects"
    transcript(projects, OLD_TASK)
    relocate.relocate(MOVES, home)
    moved = projects / claude.encode(NEW_TASK) / f"{NATIVE}.jsonl"
    assert records(moved)[0]["cwd"] == NEW_TASK


def test_a_session_in_a_subdirectory_moves_too(home: Path) -> None:
    projects = home / ".claude" / "projects"
    transcript(projects, f"{OLD}/src")
    relocate.relocate(MOVES, home)
    moved = projects / claude.encode(f"{NEW}/src") / f"{NATIVE}.jsonl"
    assert records(moved)[0]["cwd"] == f"{NEW}/src"


def test_paths_in_the_conversation_are_rewritten(home: Path) -> None:
    """Otherwise a resumed session goes on using paths that no longer exist."""
    projects = home / ".claude" / "projects"
    transcript(projects, OLD)
    relocate.relocate(MOVES, home)
    moved = projects / claude.encode(NEW) / f"{NATIVE}.jsonl"
    said = records(moved)[1]["message"]["content"][0]["text"]
    assert said == f"Read {NEW}/src/main.rs"


def test_a_sibling_whose_name_starts_the_same_is_left_alone(home: Path) -> None:
    projects = home / ".claude" / "projects"
    path = transcript(projects, f"{OLD}-other", text=f"compare with {OLD}-other/x")
    relocate.relocate(MOVES, home)
    assert path.exists()
    assert records(path)[0]["cwd"] == f"{OLD}-other"
    assert records(path)[0]["message"]["content"][0]["text"] == f"compare with {OLD}-other/x"


def test_modification_times_are_kept(home: Path) -> None:
    """They order sessions in the agents' pickers and in this index."""
    projects = home / ".claude" / "projects"
    transcript(projects, OLD)
    relocate.relocate(MOVES, home)
    moved = projects / claude.encode(NEW) / f"{NATIVE}.jsonl"
    assert moved.stat().st_mtime == MTIME


def test_claude_prompt_history_and_project_settings_move(home: Path) -> None:
    config = home / ".claude-personal"
    config.mkdir()
    (config / "history.jsonl").write_bytes(
        orjson.dumps({"display": "hi", "project": OLD, "sessionId": NATIVE}) + b"\n"
    )
    (config / ".claude.json").write_bytes(
        orjson.dumps({"projects": {OLD: {"allowedTools": ["Bash"]}, "/elsewhere": {}}})
    )
    (home / ".claude.json").write_bytes(orjson.dumps({"projects": {OLD_TASK: {}}}))
    relocate.relocate(MOVES, home)
    assert orjson.loads((config / "history.jsonl").read_bytes())["project"] == NEW
    settings = orjson.loads((config / ".claude.json").read_bytes())
    assert settings["projects"] == {NEW: {"allowedTools": ["Bash"]}, "/elsewhere": {}}
    assert orjson.loads((home / ".claude.json").read_bytes())["projects"] == {NEW_TASK: {}}


def test_codex_sessions_and_history_move(home: Path) -> None:
    """Codex's resume picker offers only the sessions whose cwd is the current directory."""
    session = home / ".codex" / "sessions" / "2026" / "11" / "28" / "rollout-1.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(orjson.dumps({"type": "session_meta", "payload": {"cwd": OLD}}) + b"\n")
    history = home / ".codex-personal" / "history.jsonl"
    history.parent.mkdir()
    history.write_text(f'{{"text":"cd {OLD_TASK}"}}\n')
    relocate.relocate(MOVES, home)
    assert orjson.loads(session.read_bytes())["payload"]["cwd"] == NEW
    assert history.read_text() == f'{{"text":"cd {NEW_TASK}"}}\n'


def test_cursor_project_directories_are_renamed(home: Path) -> None:
    projects = home / ".cursor" / "projects"
    (projects / "Users-dan-src-gitu" / "canvases").mkdir(parents=True)
    (projects / "Users-dan-src-gitu-other").mkdir()
    relocate.relocate(MOVES, home)
    assert sorted(p.name for p in projects.iterdir()) == [
        "Users-dan-src-delta-tui",
        "Users-dan-src-gitu-other",
    ]


def test_antigravity_state_moves(home: Path) -> None:
    root = home / ".gemini" / "antigravity-cli"
    (root / "cache").mkdir(parents=True)
    (root / "settings.json").write_text(f'{{"trusted": ["{OLD}"]}}')
    (root / "cache" / "last_conversations.json").write_text(f'{{"{OLD}": "abc"}}')
    relocate.relocate(MOVES, home)
    assert (root / "settings.json").read_text() == f'{{"trusted": ["{NEW}"]}}'
    assert (root / "cache" / "last_conversations.json").read_text() == f'{{"{NEW}": "abc"}}'


def test_nothing_changes_when_a_destination_is_taken(home: Path) -> None:
    projects = home / ".claude" / "projects"
    old = transcript(projects, OLD)
    (projects / claude.encode(NEW)).mkdir()
    history = home / ".claude" / "history.jsonl"
    history.write_text(f'{{"project": "{OLD}"}}\n')
    with pytest.raises(relocate.Refused):
        relocate.relocate(MOVES, home)
    assert old.exists()
    assert records(old)[0]["cwd"] == OLD
    assert history.read_text() == f'{{"project": "{OLD}"}}\n'


def test_a_dry_run_changes_nothing_and_says_what_would_change(home: Path) -> None:
    projects = home / ".claude" / "projects"
    old = transcript(projects, OLD)
    changes = relocate.relocate(MOVES, home, dry_run=True)
    assert old.exists()
    assert records(old)[0]["cwd"] == OLD
    assert (
        relocate.Change("rename", projects / claude.encode(OLD), projects / claude.encode(NEW))
        in changes
    )
    assert relocate.Change("rewrite", old) in changes


def test_moves_are_read_one_per_line_old_then_new() -> None:
    assert relocate.parse_moves(f"{OLD}\t{NEW}\n{OLD_TASK}\t{NEW_TASK}\n") == MOVES


def test_a_session_moves_by_the_directory_it_is_filed_under(home: Path) -> None:
    """Claude files a session under the directory it was started in; the cwd its
    records carry can be another one it moved to."""
    projects = home / ".claude" / "projects"
    path = transcript(projects, OLD)
    path.parent.rename(projects / claude.encode(OLD_TASK))
    relocate.relocate(MOVES, home)
    moved = projects / claude.encode(NEW_TASK) / f"{NATIVE}.jsonl"
    assert records(moved)[0]["cwd"] == NEW


def test_a_binary_file_is_left_alone_and_reported(home: Path) -> None:
    """Rewriting a path to one of another length corrupts a database or protobuf."""
    root = home / ".gemini" / "antigravity-cli" / "conversations"
    root.mkdir(parents=True)
    db = root / "c.db"
    data = b"SQLite format 3\x00" + f"\x05{OLD}/x".encode()
    db.write_bytes(data)
    changes = relocate.relocate(MOVES, home)
    assert db.read_bytes() == data
    assert relocate.Change("binary", db) in changes
