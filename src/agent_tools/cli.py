"""The agent command line."""

import dataclasses
import inspect
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import click
from rich.console import Console

import agent_sessions.cli
from agent_tools import accounts, config, hooks, pick, run, tokens
from agent_tools.ctx import OverBudget, SourceError, build, build_recipe
from agent_tools.describe import describe_issues
from agent_tools.overview import write_overview
from agent_tools.quiz import quiz

LIBEXEC = os.environ.get("AGENT_EXEC_PATH", str(Path(__file__).parent / "libexec"))

SCRIPTS = {
    "sessions-window": """Switch to the tmux window of the latest sessions picker, opening it if need be.

    \b
    agent sessions-window [show|toggle]
    The picker keeps running in its window, so coming back finds it as it was
    left. With toggle, from that window go back to the last one. Plain tmux, so
    that a key bound to it acts at once.""",
    "with-input": """Start an interactive agent with its input pre-filled from stdin.

    \b
    agent with-input [-p|--personal|-w|--work] [-m MODEL] [--name NAME] [-- AGENT [ARG...]] < FILE
    Requires tmux. Nothing is submitted.""",
    "from-issues": """Start an interactive agent with GitHub issues pre-filled in its input.

    \b
    agent from-issues [-R OWNER/REPO] [-p|--personal|-w|--work] [-m MODEL] ISSUE... [-- AGENT [ARG...]]
    ISSUE is a number or URL. Reads ~/.config/agent-from-issues.toml.""",
    "prices-refresh": "Cache OpenRouter's model list, used for codex and agy costs.",
    "prepare-session": """Prepare a context recipe for a new session described in plain language.

    \b
    agent prepare-session "DESCRIPTION OF THE SESSION"
    agent prepare-session RECIPE.toml "CHANGES"
    Each run commits the recipe in the log repo and prints the command that starts
    the session; it never starts it.""",
    "new": """Prepare a session from a description, then start it on Enter.

    \b
    agent new [-p|--personal|-w|--work] [-m MODEL] "DESCRIPTION OF THE SESSION"
    agent new [-p|--personal|-w|--work] [-m MODEL] RECIPE.toml
    Runs prepare-session and shows its report. Enter starts the session with the
    recipe's context; typed changes revise the recipe first. Requires tmux.""",
    "exfiltrate": """Get the sessions that discussed a topic to write what they know into log issues.

    \b
    agent exfiltrate [--print-prompt] "TOPIC, and optionally sessions and a target issue"
    A prompt script. It asks each session through a headless fork of it.
    --print-prompt prints the procedure, for an agent to follow itself.""",
    "suggest-command": """Suggest a zsh command line that does what stdin describes.

    \b
    agent suggest-command < DESCRIPTION
    A prompt script, used by Ctrl-X Ctrl-A in shell/agent.zsh.""",
    "mlx-serve": """Serve a local MLX model over an OpenAI-compatible API.

    \b
    agent mlx-serve [MLX_LM_SERVER_ARG...]
    Env: MLX_MODEL, MLX_PORT, MLX_MAX_TOKENS.""",
}


# Subcommands implemented in this package, which take their arguments untouched.
MODULES = {
    "run": (
        """Run a prompt non-interactively; the answer goes to stdout.

    \b
    agent run [-p|-w] [--default-identity IDENTITY] [-m MODEL] [--no-tools]                prompt from stdin
    agent run [-p|-w] [--default-identity IDENTITY] [-m MODEL] [--no-tools] FILE [ARG...]  prompt script
    agent run --print-prompt FILE [ARG...]                             print its prompt instead""",
        run.main,
    ),
    "pick": (
        """Choose a model ($AGENT_MODEL, else NAME, else fzf) and print it as JSON.

    \b
    agent pick [-p|-w] [--anywhere] [--default-identity IDENTITY] [--list] [NAME]""",
        pick.main,
    ),
}


class Script(click.Command):
    """Takes its arguments untouched, except a lone --help."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        if args == ["--help"]:
            return super().parse_args(ctx, args)
        ctx.args = args
        return []


class Agent(click.Group):
    """Lists every subcommand's full help, so that one --help documents the whole tool.

    Arguments starting with "-" that are not agent options go to start, so that e.g.
    `agent -r` resumes.
    """

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        if args[0].startswith("-"):
            return "start", start, args
        return super().resolve_command(ctx, args)

    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        with formatter.section("Commands"):
            for name in self.list_commands(ctx):
                command = self.commands[name]
                formatter.write_text(name)
                with formatter.indentation():
                    formatter.write_text(inspect.cleandoc(command.help or ""))
                formatter.write_paragraph()


@click.group(
    cls=Agent,
    invoke_without_command=True,
    context_settings={"ignore_unknown_options": True},
)
@click.option(
    "-m",
    "model",
    help="Model name from ~/.config/agent-models.toml.",
    shell_complete=lambda ctx, param, incomplete: model_names(incomplete),
)
@click.option(
    "-e",
    "effort",
    help="Effort, from the model's efforts in ~/.config/agent-models.toml.",
)
@click.option("-p", "--personal", is_flag=True, help="Use the personal identity.")
@click.option("-w", "--work", is_flag=True, help="Use the work identity.")
@click.pass_context
def cli(
    ctx: click.Context,
    model: str | None,
    effort: str | None,
    personal: bool,
    work: bool,
) -> None:
    """Start agent sessions and run prompts on a chosen model.

    With no subcommand, start an interactive session, passing other options to the
    model's CLI (e.g. `agent -r`). The model is $AGENT_MODEL if set, else -m MODEL, else
    chosen with fzf; then the effort is $AGENT_EFFORT if set, else -e EFFORT, else chosen
    with fzf, for a model with efforts. The identity is chosen by the repo's directory (see [identities] in
    agent-models.toml); -p/-w must agree with it, and are required where it has no identity.
    """
    if ctx.invoked_subcommand is None:
        start_session(model, effort, identity_flag(personal, work), [])
    elif (
        model or effort or personal or work
    ) and ctx.invoked_subcommand not in TAKES_MODEL_OPTIONS:
        raise click.UsageError(
            f"-m, -e, -p and -w do not apply to {ctx.invoked_subcommand}"
        )


@cli.command(
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True}
)
@click.option(
    "-m",
    "model",
    help="Model name from ~/.config/agent-models.toml.",
    shell_complete=lambda ctx, param, incomplete: model_names(incomplete),
)
@click.option(
    "-e",
    "effort",
    help="Effort, from the model's efforts in ~/.config/agent-models.toml.",
)
@click.option("-p", "--personal", is_flag=True, help="Use the personal identity.")
@click.option("-w", "--work", is_flag=True, help="Use the work identity.")
@click.pass_context
def start(
    ctx: click.Context,
    model: str | None,
    effort: str | None,
    personal: bool,
    work: bool,
) -> None:
    """Start an interactive session, passing other arguments to the model's CLI.

    \b
    agent start -m opus --resume abc
    """
    agent = ctx.find_root().params
    flag = identity_flag(personal or agent["personal"], work or agent["work"])
    start_session(model or agent["model"], effort or agent["effort"], flag, ctx.args)


@cli.command("context")
@click.argument("sources", nargs=-1, required=True)
@click.option("--purpose", help="What the context is for.")
@click.option("--budget", type=int, help="Maximum tokens.")
def context_command(
    sources: tuple[str, ...], purpose: str | None, budget: int | None
) -> None:
    """Print an agent's context, built from SOURCES or a RECIPE.toml, as Markdown.

    It starts with a manifest of the sources and their token counts, estimated as by
    agent count-tokens. Every source is included raw; if they exceed --budget, the
    manifest goes to stderr and nothing is output. Quote a source that has options.

    \b
    issue:N | issue:URL | GITHUB_ISSUE_URL         the body and comments (N: log repo)
    issue:N#issuecomment-ID                        one comment
    "issue:N exclude=issuecomment-ID,..."          all but those comments
    session:ID ["--whole"] ["--tools"]             agent sessions cat (without --whole,
                                                   only what followed the last compaction)
    session:ID@POINT                               the session up to that point's turn
    slack:URL | SLACK_URL                          slack-fetch
    notion:URL | NOTION_URL                        notion-fetch
    meeting:QUERY                                  tracecli transcript
    path:GLOB                                      matching files
    git:REPO@REV:GLOB                              matching files at a revision,
                                                   read from the repo, not its checkout
    \b
    agent context --purpose "implement batch cancel" --budget 80000 issue:212 \\
        session:claude:7e90a7c6 | agent with-input
    \b
    A recipe holds purpose, budget, sources, exclusions, provenance and optionally
    related_sessions (for agent quiz); relative paths in it are relative to it. Recipes are in ~/src/temporalio-etc/log/recipes.
    \b
    agent context ~/src/temporalio-etc/log/recipes/batch-cancel.toml | agent with-input
    """
    recipe = next((Path(s) for s in sources if s.endswith(".toml")), None)
    if recipe and (len(sources) > 1 or purpose or budget):
        raise click.UsageError("a recipe takes no other sources, --purpose or --budget")
    try:
        text = build_recipe(recipe) if recipe else build(list(sources), purpose, budget)
        click.echo(text, nl=False)
    except OverBudget as e:
        click.echo(e.manifest, err=True, nl=False)
        raise click.ClickException("over budget; compression is not implemented") from e
    except SourceError as e:
        raise click.ClickException(str(e)) from e


@cli.command("accounts")
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
def accounts_command(as_json: bool) -> None:
    """Show each identity's profiles, their accounts, and who each is logged in as.

    Read from ~/.config/agent-models.toml, and from each harness's login store;
    only claude says who it is logged in as. With --json, a login is null where
    the harness cannot say.
    """
    cfg = config.load()
    if as_json:
        click.echo(json.dumps(accounts.data(cfg), indent=2))
        return
    # Not on a terminal, rich would wrap at 80 columns.
    accounts.render(
        cfg, Console(highlight=False, width=None if sys.stdout.isatty() else 1000)
    )


@cli.command("agy-session-start")
def agy_session_start_command() -> None:
    """Antigravity SessionStart hook that injects the matched identity's instructions.

    Reads the hook JSON payload from stdin, resolves the identity from the repo's main
    checkout (see [identities] in ~/.config/agent-models.toml), and writes injectSteps
    JSON to stdout.
    """
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise config.ConfigError("SessionStart payload must be a JSON object")
        response = hooks.agy_session_start(payload, config.load())
    except (config.ConfigError, json.JSONDecodeError) as e:
        raise click.ClickException(str(e)) from e
    click.echo(json.dumps(response))


@cli.command("count-tokens")
@click.argument("files", nargs=-1, type=click.File())
def count_tokens_command(files: tuple[TextIO, ...]) -> None:
    """Print Claude's tokens in FILES, or stdin, estimated as characters / 2.6.

    The ratio was measured on one large context; it varies with the text.

    \b
    agent count-tokens notes.md plan.md
    agent context issue:212 | agent count-tokens
    """
    text = "".join(f.read() for f in files) if files else sys.stdin.read()
    click.echo(tokens.estimate(text))


@cli.command("describe-issues")
@click.argument("issues", nargs=-1, required=True)
def describe_issues_command(issues: tuple[str, ...]) -> None:
    """Print each issue's title, then the first-line H1s of its body and comments,
    indented.

    \b
    agent describe-issues 394 389 https://github.com/OWNER/REPO/issues/12
    ISSUE is a number (log repo) or URL.
    """
    try:
        click.echo(describe_issues(list(issues)), nl=False)
    except SourceError as e:
        raise click.ClickException(str(e)) from e


@cli.command("overview")
@click.argument("recipe", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "-m",
    "model",
    default="haiku",
    show_default=True,
    help="Model that summarises each source.",
    shell_complete=lambda ctx, param, incomplete: model_names(incomplete),
)
def overview_command(recipe: Path, model: str) -> None:
    """Open a browser page summarising a RECIPE.toml: purpose, size against the budget,
    exclusions, provenance, and each source's tokens, headings and a short summary.

    \b
    agent overview ~/src/temporalio-etc/log/recipes/batch-cancel.toml
    The page is written to a temporary directory; its path is printed.
    """
    try:
        page = write_overview(recipe.absolute(), model)
    except SourceError as e:
        raise click.ClickException(str(e)) from e
    click.echo(page)
    subprocess.run(["open", str(page)], check=True)


@cli.command("quiz")
@click.argument("recipe", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "-m",
    "model",
    help="Model for both sessions, from ~/.config/agent-models.toml.",
    shell_complete=lambda ctx, param, incomplete: model_names(incomplete),
)
@click.option(
    "-e",
    "effort",
    help="Effort, from the model's efforts in ~/.config/agent-models.toml.",
)
@click.option("-p", "--personal", is_flag=True, help="Use the personal identity.")
def quiz_command(
    recipe: Path, model: str | None, effort: str | None, personal: bool
) -> None:
    """Ask a session prepared from RECIPE.toml and an existing session the same
    questions, and show their answers one after the other.

    \b
    agent quiz -m opus ~/src/temporalio-etc/log/recipes/batch-cancel.toml
    The existing session is chosen with fzf from the recipe's related_sessions, and
    forked, so it is not changed. Each answer shows what its turn cost.
    """
    try:
        agent = click.get_current_context().find_root().params
        model, personal = model or agent["model"], personal or agent["personal"]
        chosen = {"effort": effort or agent["effort"]}

        def pick(other: bool) -> dict:
            # The forked session must use the existing session's identity, wherever the
            # recipe is; both sessions use the effort chosen for the first.
            identity = "personal" if personal or other else "work"
            pick = pick_model(model, chosen["effort"], identity, anywhere=True)
            chosen["effort"] = pick["effort"]
            return pick

        quiz(recipe.absolute(), pick)
    except SourceError as e:
        raise click.ClickException(str(e)) from e


cli.add_command(agent_sessions.cli.main, "sessions")


def script_command(
    name: str, help: str, main: Callable[[list[str]], None] | None = None
) -> click.Command:
    """libexec/agent-NAME, or `main` for a subcommand implemented in this package."""

    def callback(ctx: click.Context) -> None:
        agent = ctx.find_root().params
        options = [
            *(["--personal"] if agent["personal"] else []),
            *(["--work"] if agent["work"] else []),
            *(["-m", agent["model"]] if agent["model"] else []),
            *(["-e", agent["effort"]] if agent["effort"] else []),
        ]
        if main:
            # Click would report ctrl-c as "Aborted!" with status 1.
            try:
                main([*options, *ctx.args])
            except KeyboardInterrupt:
                sys.exit(130)
        else:
            os.execvp(f"agent-{name}", [f"agent-{name}", *options, *ctx.args])

    return Script(name, callback=click.pass_context(callback), help=help)


# Subcommands that accept agent's own -m, -e, -p and -w.
TAKES_MODEL_OPTIONS = {"start", "quiz", "with-input", "from-issues", "run", "new"}

for name, help in SCRIPTS.items():
    cli.add_command(script_command(name, help))
for name, (help, main) in MODULES.items():
    cli.add_command(script_command(name, help, main))


def identity_flag(personal: bool, work: bool) -> str | None:
    if personal and work:
        raise click.UsageError("-p and -w are mutually exclusive")
    return "personal" if personal else "work" if work else None


def start_session(
    model: str | None, effort: str | None, identity: str | None, args: list[str]
) -> None:
    chosen = pick.pick(model, effort, identity)
    os.environ.update(chosen.env)
    os.execvp(chosen.command[0], [*chosen.command, *args])


def pick_model(
    model: str | None,
    effort: str | None,
    identity: str | None,
    anywhere: bool = False,
) -> dict:
    return dataclasses.asdict(pick.pick(model, effort, identity, anywhere))


def model_names(prefix: str) -> list[str]:
    names = [m.name for m in pick.available(config.load())]
    return [name for name in names if name.startswith(prefix)]


def main() -> None:
    os.environ["PATH"] = f"{LIBEXEC}:{os.environ['PATH']}"
    cli()
