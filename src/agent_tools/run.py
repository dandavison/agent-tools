"""Run a prompt non-interactively on a model chosen by agent pick.

    agent run [-p|-w] [-m MODEL] [-e EFFORT]                  prompt from stdin, or typed at the terminal
    agent run [-p|-w] [-m MODEL] [-e EFFORT] FILE [ARG...]    prompt script; ARGs and stdin are appended
    agent run --print-prompt FILE [ARG...]                print the prompt instead of running it

A prompt script starts with e.g. `#!/usr/bin/env -S agent run -w -m luna`. -p/-w choose the
identity even in a directory that agent-models.toml gives to the other one; without them, the
identity is chosen by the directory, as for a session, or is --default-identity in a directory
that agent-models.toml gives to no identity. The model is
$AGENT_MODEL if set, else -m MODEL, else chosen with fzf if there is a terminal; likewise the
effort ($AGENT_EFFORT, -e EFFORT), for a model with efforts.
The answer goes to stdout; tool calls and cost go to stderr. --no-tools disables tools for
claude and pi; codex cannot disable them, so it gets a read-only sandbox instead; agy cannot
either, so it fails.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from agent_tools.harnesses import Unsupported, harness
from agent_tools.pick import pick


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="agent run",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    identities = parser.add_mutually_exclusive_group()
    identities.add_argument("-p", "--personal", action="store_true")
    identities.add_argument("-w", "--work", action="store_true")
    parser.add_argument("--default-identity")
    parser.add_argument("-m", dest="model")
    parser.add_argument("-e", dest="effort")
    parser.add_argument("--no-tools", action="store_true")
    parser.add_argument("--print-prompt", action="store_true")
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    if args.print_prompt:
        print(script_prompt(args.file, args.args))
        return

    if not (args.model or os.environ.get("AGENT_MODEL")) and not sys.stderr.isatty():
        sys.exit("agent run: no model: set AGENT_MODEL or pass -m")
    flag = "personal" if args.personal else "work" if args.work else None
    chosen = pick(
        args.model,
        args.effort,
        flag,
        anywhere=bool(flag),
        default_identity=args.default_identity,
        no_fzf=not sys.stderr.isatty(),
    )
    os.environ.update(chosen.env)
    prompt = script_prompt(args.file, args.args) if args.file else terminal_prompt()
    try:
        returncode = harness(chosen.harness).run(
            chosen.command, prompt, args.no_tools, chosen.price
        )
    except Unsupported as e:
        sys.exit(f"agent run: {e}")
    sys.exit(returncode)


def script_prompt(file: Path, args: list[str]) -> str:
    lines = file.read_text().splitlines(keepends=True)
    prompt = "".join(lines[1:] if lines and lines[0].startswith("#!") else lines)
    if args:
        prompt += f"\n\nArguments: {' '.join(args)}"
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    if stdin:
        prompt += f"\n\nInput:\n{stdin}"
    return prompt


def terminal_prompt() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return subprocess.run(
        ["rlwrap", "cat"], stdout=subprocess.PIPE, text=True, check=True
    ).stdout
