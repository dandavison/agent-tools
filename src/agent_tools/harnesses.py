"""The coding agent programs that models run on.

Supporting another harness is implementing Harness and adding it to HARNESSES.
"""

import json
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Protocol

DIM, RESET = ("\x1b[2m", "\x1b[0m") if sys.stderr.isatty() else ("", "")


@dataclass(frozen=True)
class Login:
    """Who a profile's harness is logged in as, as far as its login store says.

    No org means not logged in to an organization's account.
    """

    store: Path
    org: str | None
    email: str | None


class Unsupported(Exception):
    pass


class Harness(Protocol):
    name: str

    def command(self, model: str, effort: str | None) -> list[str]:
        """Argv that starts an interactive session on the model, at the effort."""
        ...

    def run(
        self,
        command: list[str],
        prompt: str,
        no_tools: bool,
        price: dict[str, float] | None,
    ) -> int:
        """Run one prompt with nobody at the keyboard, writing to Progress.

        `command` is this harness's `command` for the model and effort; `price` is the
        model's USD per million tokens, for a harness that does not report its cost.
        Raises Unsupported if `no_tools` cannot be honoured.
        """
        ...

    def login(self, env: Mapping[str, str]) -> Login | None:
        """The login of the profile whose env this is; None if the harness cannot tell."""
        ...


class Claude:
    name = "claude"

    def command(self, model: str, effort: str | None) -> list[str]:
        return ["claude", "--model", model, *(["--effort", effort] if effort else [])]

    def run(
        self,
        command: list[str],
        prompt: str,
        no_tools: bool,
        price: dict[str, float] | None,
    ) -> int:
        cmd = [*command, "--print", "--no-session-persistence"]
        cmd += ["--tools", ""] if no_tools else []
        cmd += ["--output-format", "stream-json", "--verbose", prompt]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as proc:
            progress = Progress()
            for event in events(proc.stdout):
                if event["type"] == "assistant":
                    for block in event["message"].get("content", []):
                        if block["type"] == "text":
                            progress.answer(block["text"])
                        elif block["type"] == "tool_use":
                            progress.tool(block["name"], tool_detail(block["input"]))
                elif event["type"] == "result":
                    cost = event.get("total_cost_usd") or 0
                    progress.done(
                        f"{event['subtype']}, {event['num_turns']} turns, ${cost:.4g}"
                    )
        return proc.returncode

    def login(self, env: Mapping[str, str]) -> Login | None:
        config_dir = env.get("CLAUDE_CONFIG_DIR")
        store = (
            Path(config_dir) / ".claude.json"
            if config_dir
            else Path.home() / ".claude.json"
        )
        if not store.exists():
            return Login(store, None, None)
        oauth = json.loads(store.read_text()).get("oauthAccount") or {}
        return Login(store, oauth.get("organizationUuid"), oauth.get("emailAddress"))


class Codex:
    name = "codex"

    def command(self, model: str, effort: str | None) -> list[str]:
        return [
            "codex",
            "--model",
            model,
            *(["-c", f"model_reasoning_effort={effort}"] if effort else []),
        ]

    def run(
        self,
        command: list[str],
        prompt: str,
        no_tools: bool,
        price: dict[str, float] | None,
    ) -> int:
        cmd = ["codex", "exec", *command[1:], "--skip-git-repo-check"]
        # Codex cannot disable its tools; a read-only sandbox is the nearest it has.
        cmd += ["--sandbox", "read-only"] if no_tools else []
        cmd += ["--ephemeral", "--json", prompt]
        # Codex logs to stderr; its errors also appear as events in the JSON stream.
        with subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as proc:
            progress = Progress()
            for event in events(proc.stdout):
                item = event.get("item", {})
                if event["type"] == "item.started":
                    progress.tool(item["type"], item.get("command", ""))
                elif (
                    event["type"] == "item.completed"
                    and item["type"] == "agent_message"
                ):
                    progress.answer(item["text"])
                elif event["type"] == "item.completed" and item["type"] == "error":
                    progress.note(f"[error: {item['message']}]")
                elif event["type"] == "turn.failed":
                    progress.done(f"failed: {event['error']['message']}")
                elif event["type"] == "turn.completed":
                    progress.done(token_cost(codex_usage(event["usage"]), price))
        return proc.returncode

    def login(self, env: Mapping[str, str]) -> Login | None:
        return None


class Agy:
    """Google's Antigravity CLI."""

    name = "agy"

    def command(self, model: str, effort: str | None) -> list[str]:
        # agy lists each model once per effort, as ID-EFFORT, and rejects --effort for
        # some models (Neon), so the effort goes in the id.
        return ["agy", "--model", f"{model}-{effort}" if effort else model]

    def run(
        self,
        command: list[str],
        prompt: str,
        no_tools: bool,
        price: dict[str, float] | None,
    ) -> int:
        if no_tools:
            raise Unsupported("agy cannot disable its tools")
        # agy has no way to not save the conversation. --print takes the prompt as its
        # value, so it must be last.
        cmd = [*command, "--output-format", "stream-json", "--print", prompt]
        with subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True
        ) as proc:
            progress = Progress()
            for event in events(proc.stdout):
                if event["event"] == "step_update":
                    step = event["step_update"]
                    if step["step_type"] == "tool" and step["state"] == "ACTIVE":
                        info = step.get("tool_info", {})
                        progress.tool(
                            step["tool_name"], tool_detail(info.get("parameters", {}))
                        )
                    elif step["step_type"] == "agent_response":
                        progress.stream(step.get("text_delta", ""))
                elif event["event"] == "result":
                    result = event["result"]
                    progress.end_stream()
                    if result["status"] == "SUCCESS":
                        progress.done(token_cost(agy_usage(result["usage"]), price))
                    else:
                        progress.done(
                            f"failed: {result.get('error', result['status'])}"
                        )
        return proc.returncode

    def login(self, env: Mapping[str, str]) -> Login | None:
        return None


class Pi:
    name = "pi"

    def command(self, model: str, effort: str | None) -> list[str]:
        if effort:
            raise Unsupported("efforts are not supported for pi")
        return ["pi", "--model", model]

    def run(
        self,
        command: list[str],
        prompt: str,
        no_tools: bool,
        price: dict[str, float] | None,
    ) -> int:
        cmd = [*command, "--print", "--no-session"]
        cmd += ["--no-tools"] if no_tools else []
        cmd += [prompt]
        return subprocess.run(cmd, check=False).returncode

    def login(self, env: Mapping[str, str]) -> Login | None:
        return None


HARNESSES: dict[str, Harness] = {h.name: h for h in [Claude(), Codex(), Agy(), Pi()]}


def harness(name: str) -> Harness:
    if name not in HARNESSES:
        raise Unsupported(f"no harness {name}; harnesses are {', '.join(HARNESSES)}")
    return HARNESSES[name]


def events(stdout: IO[str] | None) -> Iterator[dict[str, Any]]:
    assert stdout is not None
    for line in stdout:
        yield json.loads(line)


def tool_detail(tool_input: dict[str, Any]) -> str:
    for key in (
        "command",
        "CommandLine",
        "file_path",
        "path",
        "pattern",
        "skill",
        "url",
        "query",
    ):
        if key in tool_input:
            return " ".join(str(tool_input[key]).split())
    return ""


@dataclass(frozen=True)
class Usage:
    """Tokens, split as they are priced. `input` excludes cached and written."""

    input: int
    cached_input: int
    cache_write: int
    output: int


def codex_usage(usage: dict[str, int]) -> Usage:
    cached, written = usage["cached_input_tokens"], usage["cache_write_input_tokens"]
    return Usage(
        usage["input_tokens"] - cached - written,
        cached,
        written,
        usage["output_tokens"],
    )


def agy_usage(usage: dict[str, int]) -> Usage:
    # agy's input_tokens excludes cache reads. Thinking is billed as output; whether
    # agy's output_tokens already includes thinking_tokens is not known, and if it does
    # this overcounts.
    return Usage(
        usage["input_tokens"],
        usage["cache_read_tokens"],
        0,
        usage["output_tokens"] + usage["thinking_tokens"],
    )


def token_cost(usage: Usage, price: dict[str, float] | None) -> str:
    if price is None:
        return f"{usage.input + usage.cached_input + usage.cache_write + usage.output} tokens"
    cost = (
        usage.input * price["input"]
        + usage.cached_input * price["cached_input"]
        + usage.cache_write * price["cache_write"]
        + usage.output * price["output"]
    ) / 1e6
    return f"${cost:.4g}"


class Progress:
    """Answer text to stdout; one line per tool call and status to stderr."""

    def __init__(self) -> None:
        self.mid_line = False

    def answer(self, text: str) -> None:
        print(text, flush=True)

    def stream(self, delta: str) -> None:
        """Part of an answer that arrives in pieces."""
        if delta:
            self.mid_line = not delta.endswith("\n")
            print(delta, end="", flush=True)

    def end_stream(self) -> None:
        if self.mid_line:
            self.mid_line = False
            print(flush=True)

    def tool(self, name: str, detail: str = "") -> None:
        self.end_stream()
        width = shutil.get_terminal_size().columns
        line = f"[tool: {name}] {detail}".rstrip()
        self.note(line if len(line) <= width else line[: width - 1] + "…")

    def note(self, text: str) -> None:
        print(f"{DIM}{text}{RESET}", file=sys.stderr, flush=True)

    def done(self, summary: str) -> None:
        self.note(f"--- done: {summary} ---")
