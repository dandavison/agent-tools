"""The skill: what an agent needs to know before its first call.

Generated from the command tree rather than written by hand, so it cannot drift
from the CLI it describes.
"""

from pathlib import Path
from textwrap import dedent

import click

COMMAND = "agent sessions"

SKILLS_DIR = Path.home() / ".agents" / "skills" / "agent-sessions"

FRONTMATTER = """---
name: agent-sessions
description: >-
  Find and resume past work done with coding agents. Use when the user refers to
  something they did before — "the conversation where we…", "what did I decide
  about…", "pick up where I left off on…" — or asks how much context a piece of
  work used, where it branched, or what they said in it.
---
"""

PREAMBLE = """
# agent-sessions

Finds past sessions with coding agents — Claude Code and others — and resumes
them.

Output adapts to the caller: you will get TSV with nothing truncated, and full
ids and timestamps. Add `--json` for a structured payload, `-q` for bare ids to
pipe. Hints and errors go to stderr; only data goes to stdout.

Exit codes: 0 found something, 1 found nothing, 2 you called it wrong.

## Typical use

    agent sessions search "worktree relocation" -p wormhole   # find it
    agent sessions show <id> --turns                          # read what was said
    agent sessions resume <id>                                # pick it back up

Ids round-trip: whatever `search` prints is accepted by every other command,
and any unambiguous prefix will do — `agent sessions show 7daeb` is enough.

## Worth knowing

- Every command prints the next one to run, with the id filled in. Follow it
  rather than spending a call on `--help`.
- `search` covers only the project of the directory it is run in, with its
  tasks. Add `-A` for every project, or `-p` to name others.
- Every word must occur in one message, as a case-insensitive substring.
  `--words` gives stemmed word search instead: `relocate` finds "relocating".
- `search --turns` lists each matching turn as `<id>@<point>`, which `cat`
  and `resume` take.
- Tool calls and their output are not indexed, so `search` matches what was
  said, not what was run. Use `agent sessions cat <id> --tools` to see commands.
- Context size is the peak the session reached, not a sum of its turns.
- The index is a cache over transcript files, refreshed by `agent sessions sync`.

## Commands
"""


def generate(command: click.Group | None = None) -> str:
    """One line per command, plus the flags that are not self-evident."""
    from agent_sessions.cli import main

    command = command if command is not None else main
    lines = [FRONTMATTER.strip(), PREAMBLE.rstrip(), "", *commands(command, COMMAND)]
    return "\n".join(lines).rstrip() + "\n"


def commands(
    command: click.Group, prefix: str, exclude: frozenset[str] = frozenset()
) -> list[str]:
    """Each subcommand of `command`, invoked as `prefix`, except those in `exclude`.

    `exclude` holds command names and option parameter names; an excluded option is left
    out of every command's option list.
    """
    lines = []
    for name, sub in sorted(command.commands.items()):
        if name in exclude:
            continue
        lines.append(f"### `{' '.join([prefix, name, *_arguments(sub)])}`")
        lines.append("")
        lines.append(_summary(sub))
        if options := _options(sub, exclude):
            lines.append("")
            lines += options
        if examples := _examples(sub):
            lines.append("")
            lines += examples
        lines.append("")
    return lines


def body() -> str:
    """The skill without its frontmatter.

    The frontmatter tells a skill loader when to reach for this; a model reading
    the skill directly has already reached for it, and the YAML is only noise.
    """
    return generate().split("---\n", 2)[-1].lstrip("\n")


def _examples(command: click.Command) -> list[str]:
    """Worked examples, which an agent matches against faster than it reads prose.

    Indentation is preserved, not stripped: a comment continued onto the next
    line only reads as a continuation if it stays under the one it follows.
    """
    if not command.epilog:
        return []
    body = command.epilog.replace("\b\n", "").replace("Examples\n", "")
    return ["```", *dedent(body).strip("\n").splitlines(), "```"]


def _arguments(command: click.Command) -> list[str]:
    ctx = click.Context(command)
    return [p.make_metavar(ctx) for p in command.params if isinstance(p, click.Argument)]


def _summary(command: click.Command) -> str:
    return (command.help or "").strip().split("\n\n")[0].replace("\n    ", " ")


# Flags every command carries; repeating them per command would only cost context.
UNIVERSAL = {"help", "fmt", "as_json", "quiet"}


def _options(command: click.Command, exclude: frozenset[str] = frozenset()) -> list[str]:
    lines = []
    for param in command.params:
        if (
            not isinstance(param, click.Option)
            or param.name in UNIVERSAL
            or param.name in exclude
        ):
            continue
        flags = ", ".join(param.opts)
        lines.append(f"- `{flags}` — {param.help or ''}".rstrip(" —"))
    return lines


def install(directory: Path = SKILLS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text(generate())
    return path
