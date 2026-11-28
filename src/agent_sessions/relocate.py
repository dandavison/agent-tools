"""Moving the sessions had in a directory along with the directory.

Every agent finds a session by the absolute path it was had in: Claude and
Cursor in a directory named after it, and all of them in what they record. When
a directory moves, each mention of the old path is rewritten and each directory
named after it is renamed, so an agent started in the new place offers the
session again.

The text of a transcript is rewritten too, not only its recorded cwd: a resumed
session would otherwise go on using paths that no longer exist. That also
rewrites what was said, which is the price of being able to resume. Modification
times are kept, since they order sessions in pickers.

Antigravity's layout is not documented; what is rewritten there is every text
file under its config dir that mentions a path, except its logs. It keeps
conversations in SQLite databases, which are left unchanged and reported: a
byte-level rewrite would corrupt them.

The agents must not be running in the moved directories: they would go on
writing under the old paths. Nothing here checks that.
"""

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import orjson

from agent_sessions.sources import claude

# What may follow a path in text for the match to be that path and not a
# sibling whose name starts the same.
_NAME_CHAR = rb"[A-Za-z0-9_.\-]"


class Refused(Exception):
    """Nothing was changed."""


@dataclass(frozen=True, slots=True)
class Change:
    kind: str  # "rename", "rewrite", or "binary" for a file left mentioning an old path
    path: Path
    to: Path | None = None


def parse_moves(text: str) -> list[tuple[str, str]]:
    """One move per line: the old path, a tab, the new path."""
    moves = []
    for line in text.splitlines():
        if not line.strip():
            continue
        old, sep, new = line.partition("\t")
        if not sep or not old or not new:
            raise ValueError(f"expected OLD<tab>NEW, got {line!r}")
        moves.append((old, new))
    return moves


def relocate(moves: list[tuple[str, str]], home: Path, dry_run: bool = False) -> list[Change]:
    """Rewrite every agent's record of each old path to its new one, or change nothing."""
    for old, new in moves:
        if not (old.startswith("/") and new.startswith("/")):
            raise ValueError(f"paths must be absolute: {old} -> {new}")
    mover = _Mover(moves)
    mentioning = [p for p in _files(home) if mover.mentions(p)]
    rewrites = [Change("rewrite", p) for p in mentioning if _is_text(p)]
    binary = [Change("binary", p) for p in mentioning if not _is_text(p)]
    renames = list(_renames(home, mover))
    for change in renames:
        assert change.to is not None
        if change.to.exists():
            raise Refused(f"{change.path} would move to {change.to}, which already exists")
    if dry_run:
        return renames + rewrites + binary
    for change in rewrites:
        mover.rewrite(change.path)
    for change in renames:
        assert change.to is not None
        change.path.rename(change.to)
    return renames + rewrites + binary


class _Mover:
    def __init__(self, moves: list[tuple[str, str]]) -> None:
        # Longest first, so a worktree inside a moved directory takes its own move.
        self._moves = moves
        ordered = sorted(moves, key=lambda m: len(m[0]), reverse=True)
        self._new = {old.encode(): new.encode() for old, new in ordered}
        alternatives = b"|".join(re.escape(old.encode()) for old, _ in ordered)
        self._pattern = re.compile(rb"(" + alternatives + rb")(?!" + _NAME_CHAR + rb")")

    def moves(self) -> list[tuple[str, str]]:
        return self._moves

    def mentions(self, path: Path) -> bool:
        return self._pattern.search(path.read_bytes()) is not None

    def rewrite(self, path: Path) -> None:
        stat = path.stat()
        data = self._pattern.sub(lambda m: self._new[m.group(1)], path.read_bytes())
        path.write_bytes(data)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    def path(self, path: str) -> str | None:
        """The new path for `path`, or None when no move covers it."""
        m = self._pattern.match(path.encode())
        if m is None or (m.end() < len(path) and path[m.end()] != "/"):
            return None
        return (self._new[m.group(1)] + path.encode()[m.end() :]).decode()


def _files(home: Path) -> Iterator[Path]:
    """Every file in which an agent records the paths its sessions were had in."""
    roots: list[Path] = [home / ".claude.json"]
    for config in _dirs(home, ".claude*"):
        roots += [config / "projects", config / "history.jsonl", config / ".claude.json"]
    for config in _dirs(home, ".codex*"):
        roots += [config / "sessions", config / "history.jsonl"]
    roots.append(home / ".cursor" / "projects")
    antigravity = home / ".gemini" / "antigravity-cli"
    if antigravity.is_dir():
        roots += [p for p in antigravity.iterdir() if p.name != "log"]
    for root in roots:
        if root.is_file() and not root.is_symlink():
            yield root
        elif root.is_dir():
            yield from (p for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink())


def _is_text(path: Path) -> bool:
    """Whether a path can be rewritten in place: in a database or protobuf, a
    string's length is recorded beside it, and a path of another length corrupts it."""
    data = path.read_bytes()
    if b"\x00" in data:
        return False
    try:
        data.decode()
    except UnicodeDecodeError:
        return False
    return True


def _renames(home: Path, mover: _Mover) -> Iterator[Change]:
    """Directories named after a moved path, and the names they should have now."""
    for config in _dirs(home, ".claude*"):
        projects = config / "projects"
        if not projects.is_dir():
            continue
        for project in sorted(p for p in projects.iterdir() if p.is_dir()):
            cwd = _named_after(project, mover)
            if cwd and (new := mover.path(cwd)):
                yield Change("rename", project, projects / claude.encode(new))
    cursor = home / ".cursor" / "projects"
    if cursor.is_dir():
        # Cursor records no cwd beside its project directory, so only a directory
        # named exactly after a moved path can be told apart from its siblings.
        named = {_cursor_encode(old): _cursor_encode(new) for old, new in mover.moves()}
        for project in sorted(p for p in cursor.iterdir() if p.is_dir()):
            if project.name in named:
                yield Change("rename", project, cursor / named[project.name])


def _named_after(project: Path, mover: _Mover) -> str | None:
    """The path a Claude project directory is named after.

    Claude files a session under the directory it was started in, but the cwd
    its records carry follows the session if it moves elsewhere, and the name
    alone cannot be decoded, since `/` and `-` both encode to `-`. So the name is
    matched against every cwd recorded in it, and then against the moved paths.
    """
    prefixes = [claude.encode(old) for old, _ in mover.moves()]
    if not any(project.name == p or project.name.startswith(p + "-") for p in prefixes):
        return None
    for transcript in sorted(project.glob("*.jsonl")):
        with transcript.open("rb") as f:
            for line in f:
                if b'"cwd"' not in line:
                    continue
                try:
                    cwd = orjson.loads(line).get("cwd")
                except orjson.JSONDecodeError:
                    continue
                if isinstance(cwd, str) and claude.encode(cwd) == project.name:
                    return cwd
    return next((old for old, _ in mover.moves() if claude.encode(old) == project.name), None)


def _cursor_encode(path: str) -> str:
    return claude.encode(path).lstrip("-")


def _dirs(home: Path, pattern: str) -> list[Path]:
    return sorted(p for p in home.glob(pattern) if p.is_dir())
