"""Starting `serve` again when its own source changes, so an edit shows on the next request.

Polls file mtimes once a second rather than using a file-system watcher, which
would be a dependency for the sake of a second. The restart is an exec of the
same command line, so any request in flight at that moment is dropped.
"""

import os
import sys
import time
from pathlib import Path
from threading import Thread

PACKAGE = Path(__file__).parent
WATCHED = ("*.py", "*.html")


def snapshot(root: Path = PACKAGE) -> dict[Path, int]:
    return {p: p.stat().st_mtime_ns for pattern in WATCHED for p in root.rglob(pattern)}


def argv(given: list[str]) -> list[str]:
    """The command line to start again with. A restart has no reason to open a browser."""
    return given if "--no-open" in given else [*given, "--no-open"]


def start() -> None:
    """Watch the package from a daemon thread, and exec when anything in it changes."""
    Thread(target=_watch, daemon=True).start()


def _watch() -> None:
    before = snapshot()
    while True:
        time.sleep(1)
        if snapshot() != before:
            print("source changed; restarting", file=sys.stderr)
            os.execv(sys.executable, [sys.executable, *argv(sys.argv)])
