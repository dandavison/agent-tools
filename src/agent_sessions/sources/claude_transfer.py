"""Moving a Claude session from one account's config dir to another's.

Everything Claude keeps for a session moves: the transcript, the directory
beside it (subagent transcripts, tool output, the title), `session-env/<id>/`,
and the session's lines in `history.jsonl`. Pasted text that those lines refer
to is copied into the other account's `paste-cache/`; it is content-addressed
and may be shared, so the original is left.

Claude's on-disk layout is not documented, so the config dir is searched for
anything else that mentions the session, and any mention not listed above
refuses the transfer rather than leaving part of the session behind. Debug
logs and the registrations of processes that have exited are known to mention
sessions and are left where they are.

Every step is undone if a later one fails, so a transfer either completes or
leaves both accounts exactly as they were. A copy of the transcript and the
directory beside it is kept under `backups` first.

Forks of the session stay in the account they were made in, and the index's
record of which session they forked from then refers to an id that no longer
exists.
"""

import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import orjson

from agent_sessions.sources import claude

HISTORY = claude.HISTORY
# Directories under a config dir that mention sessions without being part of one.
IGNORED = ("debug",)


class Refused(Exception):
    """The transfer did not happen, and nothing in either account was changed."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{reason} Nothing has been changed.")


class Inconsistent(Exception):
    """A transfer failed and undoing it failed too. Both accounts need looking at."""


def transfer(native_id: str, source: Path, destination: Path, backups: Path) -> Path:
    """Move a session from the `source` config dir to `destination`. Returns its new transcript."""
    _check_not_running(native_id, source, destination)
    transcript = _transcript(native_id, source)
    project = transcript.parent.name
    moves = [(transcript, destination / "projects" / project / transcript.name)]
    for beside in (transcript.with_suffix(""), source / "session-env" / native_id):
        if beside.exists():
            moves.append((beside, destination / beside.relative_to(source)))
    _check_nothing_unknown(native_id, source, {m[0] for m in moves})
    _check_destination(native_id, destination, [m[1] for m in moves])
    _check_one_filesystem(source, destination)
    lines, kept = _history(source / HISTORY, native_id)
    if _history(destination / HISTORY, native_id)[0]:
        raise Refused(f"{destination / HISTORY} already has prompts from {native_id}.")
    pastes = _pastes(lines, source, destination)
    nodes = _nodes(transcript)
    _backup(native_id, [m[0] for m in moves[:2]], backups)

    undo: list[Callable[[], None]] = []
    try:
        for src, dst in pastes:
            for made in _make_parents(dst):
                undo.append(made.rmdir)
            shutil.copy2(src, dst)
            undo.append(dst.unlink)
        for src, dst in moves:
            for made in _make_parents(dst):
                undo.append(made.rmdir)
            os.replace(src, dst)
            undo.append(lambda src=src, dst=dst: os.replace(dst, src))
        if lines:
            _append(destination / HISTORY, lines)
            undo.append(lambda: _remove_lines(destination / HISTORY, native_id))
            _rewrite(source / HISTORY, kept)
            undo.append(lambda: _append(source / HISTORY, lines))
        moved = moves[0][1]
        _verify(native_id, source, destination, moved, nodes)
    except Exception as e:
        _undo(undo, e)
        raise Refused(f"The transfer failed ({e}) and was undone.") from e
    return moved


def _check_not_running(native_id: str, *config_dirs: Path) -> None:
    if running := _running(native_id, *config_dirs):
        raise Refused(f"{native_id} is running in {running}. Close it first.")


def _running(native_id: str, *config_dirs: Path) -> Path | None:
    return next((d for d in config_dirs if native_id in claude.live(d / claude.SESSIONS)), None)


def _transcript(native_id: str, source: Path) -> Path:
    found = sorted((source / "projects").glob(f"*/{native_id}.jsonl"))
    if len(found) != 1:
        raise Refused(f"Expected one transcript for {native_id} in {source}, found {len(found)}.")
    return found[0]


def _check_nothing_unknown(native_id: str, source: Path, moving: set[Path]) -> None:
    """Refuse if anything in the config dir mentions the session and is not handled here."""
    unknown = []
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if any(path == m or m in path.parents for m in moving):
            continue
        if relative.parts[0] in IGNORED or relative == Path(HISTORY):
            continue
        if native_id in path.name:
            unknown.append(path)
            continue
        # Other transcripts mention the session when they are forks of it, which is not state of it.
        unread = relative.parts[0] == "projects" or not path.is_file() or path.is_symlink()
        if unread or (relative.parts[0] == claude.SESSIONS and _exited(path)):
            continue
        if _mentions(path, native_id):
            unknown.append(path)
    if unknown:
        listed = ", ".join(str(p) for p in unknown[:5])
        raise Refused(f"{native_id} has state this does not know how to move: {listed}.")


def _mentions(path: Path, native_id: str) -> bool:
    try:
        return native_id.encode() in path.read_bytes()
    except OSError as e:
        raise Refused(f"Could not read {path} to check it for {native_id} ({e}).") from e


def _exited(registration: Path) -> bool:
    record = orjson.loads(registration.read_bytes())
    return not claude._alive(record.get("pid"))


def _check_destination(native_id: str, destination: Path, targets: list[Path]) -> None:
    if existing := sorted((destination / "projects").glob(f"*/{native_id}*")):
        raise Refused(f"{destination} already has {existing[0]}.")
    if taken := [t for t in targets if t.exists()]:
        raise Refused(f"{taken[0]} already exists.")


def _check_one_filesystem(source: Path, destination: Path) -> None:
    """A rename is only atomic, and only undoable, within one filesystem."""
    if source.stat().st_dev != destination.stat().st_dev:
        raise Refused(f"{source} and {destination} are on different filesystems.")


def _history(path: Path, native_id: str) -> tuple[list[bytes], list[bytes]]:
    """This session's lines, and everyone else's. A line that does not parse is someone else's."""
    if not path.exists():
        return [], []
    mine, theirs = [], []
    for line in path.read_bytes().splitlines(keepends=True):
        try:
            ours = orjson.loads(line).get("sessionId") == native_id
        except orjson.JSONDecodeError:
            ours = False
        (mine if ours else theirs).append(line if line.endswith(b"\n") else line + b"\n")
    return mine, theirs


def _pastes(lines: list[bytes], source: Path, destination: Path) -> list[tuple[Path, Path]]:
    """The cached pastes these prompts refer to that the destination does not have yet."""
    wanted = []
    for line in lines:
        for pasted in (orjson.loads(line).get("pastedContents") or {}).values():
            if isinstance(pasted, dict) and (digest := pasted.get("contentHash")):
                src = source / "paste-cache" / f"{digest}.txt"
                dst = destination / "paste-cache" / src.name
                if not src.exists():
                    raise Refused(f"A prompt refers to {src}, which is missing.")
                if dst.exists() and dst.read_bytes() != src.read_bytes():
                    raise Refused(f"{dst} exists with different contents.")
                if not dst.exists() and (src, dst) not in wanted:
                    wanted.append((src, dst))
    return wanted


def _nodes(transcript: Path) -> int:
    delta = claude.parse(transcript, claude._read(transcript))
    return len(delta.nodes) if delta else 0


def _backup(native_id: str, paths: list[Path], backups: Path) -> None:
    into = backups / f"{time.strftime('%Y%m%dT%H%M%S')}-{native_id}"
    try:
        into.mkdir(parents=True)
        for path in paths:
            if path.is_dir():
                shutil.copytree(path, into / path.name)
            else:
                shutil.copy2(path, into / path.name)
    except OSError as e:
        raise Refused(f"Could not back up to {into} ({e}).") from e


def _make_parents(path: Path) -> list[Path]:
    """Create the parents of `path` that are missing, and return them deepest first."""
    missing = [p for p in reversed(path.parents) if not p.exists()]
    for p in missing:
        p.mkdir()
    return missing


def _append(path: Path, lines: list[bytes]) -> None:
    with path.open("ab") as f:
        f.write(b"".join(lines))


def _rewrite(path: Path, lines: list[bytes]) -> None:
    """Replace a history file, keeping whatever was appended to it while it was read."""
    read = path.read_bytes()
    with path.open("rb") as f:
        f.seek(len(read))
        arrived = f.read()
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_bytes(b"".join(lines) + arrived)
    os.replace(temp, path)


def _remove_lines(path: Path, native_id: str) -> None:
    _rewrite(path, _history(path, native_id)[1])


def _verify(native_id: str, source: Path, destination: Path, moved: Path, nodes: int) -> None:
    if _transcript(native_id, destination) != moved:
        raise RuntimeError(f"{moved} is not where the destination's transcript is")
    if list((source / "projects").glob(f"*/{native_id}.jsonl")):
        raise RuntimeError(f"{native_id} is still in {source}")
    if _nodes(moved) != nodes:
        raise RuntimeError(f"{moved} does not read back as the transcript that was moved")
    if running := _running(native_id, source, destination):
        raise RuntimeError(f"{native_id} was started in {running} during the transfer")


def _undo(undo: list[Callable[[], None]], cause: Exception) -> None:
    failures = []
    for step in reversed(undo):
        try:
            step()
        except Exception as e:  # noqa: BLE001 — every step is attempted, and all are reported
            failures.append(e)
    if failures:
        raise Inconsistent(
            f"The transfer failed ({cause}), and undoing it failed too: {failures}."
            " Both accounts need checking by hand; the backup is under ~/.agent-sessions."
        ) from cause
