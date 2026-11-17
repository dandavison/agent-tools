"""Fixtures for tests whose agent subprocesses count tokens: no Anthropic credentials, or a
fake Anthropic API."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture
def no_anthropic_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the user's Anthropic credentials from subprocesses: no ANTHROPIC_* variables,
    and a HOME without ~/.config/anthropic, where `ant auth login` keeps profiles."""
    for name in [n for n in os.environ if n.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))


@dataclass
class FakeAnthropic:
    """Counts a message's tokens as its characters, and records each request. A `status`
    other than 200 fails every request, telling the SDK not to retry. A `barrier` holds
    each request until that many are in flight, and fails them if they never are."""

    url: str
    requests: list[dict] = field(default_factory=list)
    status: int = 200
    barrier: threading.Barrier | None = None


@pytest.fixture
def anthropic_api(
    no_anthropic_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FakeAnthropic]:
    """A fake Anthropic API that subprocesses use, with an API key."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            # The API accepts a key in either header.
            bearer = self.headers.get("Authorization", "").removeprefix("Bearer ")
            api_key = self.headers.get("x-api-key") or bearer
            api.requests.append({"path": self.path, "api_key": api_key, **body})
            status = api.status
            if api.barrier:
                try:
                    api.barrier.wait()
                except threading.BrokenBarrierError:
                    status = 500
            reply = (
                {"input_tokens": len(body["messages"][0]["content"])}
                if status == 200
                else {
                    "type": "error",
                    "error": {"type": "api_error", "message": f"fake failure {status}"},
                }
            )
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("x-should-retry", "false")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    api = FakeAnthropic(f"http://127.0.0.1:{server.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
    yield api
    server.shutdown()
    server.server_close()
