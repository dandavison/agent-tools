"""Choose a model from ~/.config/agent-models.toml and print it as JSON.

The model is $AGENT_MODEL if set, else NAME, else chosen with fzf (offered in
most-recently-used order, tracked separately per identity). Then, for a model with
`efforts`, the effort is $AGENT_EFFORT if set, else -e EFFORT, else chosen with fzf, starting on
the model's default `effort` (with --no-fzf, the default is used without asking). It is always
passed to the harness, so that a harness's own saved default (e.g. from claude's /effort) never
applies.

The identity (work or personal) is the one whose `paths` contain the repo's main checkout
(the parent of its git common dir, so a worktree counts as its repo; for a submodule, its own
checkout), or the current directory outside a repo. -p/-w must agree with that. Where no
identity's paths match, the identity is -p/-w, else --default-identity, else it is an error.
With --anywhere, -p/-w override the paths, for prompt scripts whose directory is incidental.
The profile is the identity's profile for the model's harness.

Output: {"name", "harness", "model", "identity", "profile", "effort", "command", "env",
"price"}, where command is the argv that starts the harness on the model at the effort, env
holds the profile's variables, and price is the model's USD per million tokens (from the
OpenRouter model list cached by agent prices-refresh), or null if the model has no
`openrouter` id. Models with a `health` URL are offered only if that URL responds.
Fails if the profile's harness is logged in to an org that none of the profile's accounts
has, so that a /login to the wrong account does not go unnoticed; only claude can tell.
"""

import argparse
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from agent_tools import config
from agent_tools.config import Config, ConfigError, Model, Profile
from agent_tools.harnesses import Unsupported, harness

PRICES_PATH = Path(
    os.environ.get("AGENT_PRICES", "~/.cache/agent-prices/openrouter-models.json")
).expanduser()


@dataclass(frozen=True)
class Pick:
    name: str
    harness: str
    model: str
    identity: str
    profile: str
    effort: str | None
    command: list[str]
    env: dict[str, str]
    price: dict[str, float] | None


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="agent pick", description=__doc__)
    parser.add_argument("name", nargs="?")
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("-p", "--personal", action="store_true")
    flags.add_argument("-w", "--work", action="store_true")
    parser.add_argument(
        "--anywhere", action="store_true", help="-p/-w override the identity paths"
    )
    parser.add_argument(
        "--default-identity", help="the identity where no identity's paths match"
    )
    parser.add_argument("-e", dest="effort", help="one of the model's efforts")
    parser.add_argument("--no-fzf", action="store_true", help="fail instead of asking")
    parser.add_argument("--list", action="store_true", help="print available models")
    args = parser.parse_args(argv)
    if args.list:
        print(format_rows(available(load())), end="")
        return
    flag = "personal" if args.personal else "work" if args.work else None
    chosen = pick(
        args.name, args.effort, flag, args.anywhere, args.default_identity, args.no_fzf
    )
    print(json.dumps(dataclasses.asdict(chosen)))


def pick(
    name: str | None,
    effort: str | None,
    flag: str | None,
    anywhere: bool = False,
    default_identity: str | None = None,
    no_fzf: bool = False,
) -> Pick:
    cfg = load()
    try:
        identity = cfg.identity(flag, anywhere, default_identity)
        models = order_by_recency(available(cfg), identity.name)
        name = os.environ.get("AGENT_MODEL") or name
        model = find(
            models, name or fzf(format_rows(models), f"identity: {identity.name}")
        )
        profile = identity.profile(model.harness)
        effort = choose_effort(model, os.environ.get("AGENT_EFFORT") or effort, no_fzf)
        check_login(profile)
        command = harness(model.harness).command(model.id, effort)
    except (ConfigError, Unsupported) as e:
        sys.exit(f"agent pick: {e}")
    record_pick(identity.name, model.name)
    return Pick(
        model.name,
        model.harness,
        model.id,
        identity.name,
        profile.name,
        effort,
        command,
        profile.env,
        price(model.openrouter) if model.openrouter else None,
    )


def load() -> Config:
    try:
        return config.load()
    except ConfigError as e:
        sys.exit(f"agent pick: {config.PATH}: {e}")


def choose_effort(model: Model, effort: str | None, no_fzf: bool) -> str | None:
    if not model.efforts:
        if effort:
            raise ConfigError(f"{model.name} has no efforts")
        return None
    if not effort and no_fzf:
        if not model.effort:
            raise ConfigError(
                f"no effort for {model.name}: set AGENT_EFFORT or pass -e"
            )
        effort = model.effort
    effort = effort or fzf(
        "".join(f"{e}\n" for e in model.efforts),
        f"{model.name} effort",
        model.efforts.index(model.effort) + 1 if model.effort else 1,
    )
    if effort not in model.efforts:
        raise ConfigError(
            f"{model.name} efforts are {', '.join(model.efforts)}, not {effort}"
        )
    return effort


def check_login(profile: Profile) -> None:
    orgs = {a.org for a in profile.accounts if a.org}
    if not orgs:
        return
    login = harness(profile.harness).login(profile.env)
    if login and login.org and login.org not in orgs:
        command = " ".join(
            [*(f"{k}={v}" for k, v in profile.env.items()), profile.harness]
        )
        raise ConfigError(
            f"{login.store} is logged in to org {login.org} ({login.email}), but the"
            f" {profile.name} profile's accounts are in {', '.join(sorted(orgs))}.\n"
            f"Run /login in: {command}"
        )


def available(cfg: Config) -> list[Model]:
    return [m for m in cfg.models if is_healthy(m)]


def history_path() -> Path:
    return Path(
        os.environ.get("AGENT_PICK_HISTORY", "~/.local/state/agent/pick-history.json")
    ).expanduser()


def load_history() -> dict[str, list[str]]:
    path = history_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def order_by_recency(models: list[Model], identity: str) -> list[Model]:
    recent = load_history().get(identity, [])
    rank = {name: i for i, name in enumerate(recent)}
    return sorted(models, key=lambda m: (m.name not in rank, rank.get(m.name, 0)))


def record_pick(identity: str, model_name: str) -> None:
    history = load_history()
    history[identity] = [
        model_name,
        *(name for name in history.get(identity, []) if name != model_name),
    ]
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(history, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def is_healthy(model: Model) -> bool:
    if not model.health:
        return True
    try:
        urllib.request.urlopen(model.health, timeout=0.5)
        return True
    except OSError:
        return False


def format_rows(models: list[Model]) -> str:
    width = max((len(m.name) for m in models), default=0)
    return "".join(f"{m.name:<{width}}  {m.harness:<6}  {m.id}\n" for m in models)


def price(openrouter_id: str) -> dict[str, float]:
    if not PRICES_PATH.exists():
        sys.exit(f"agent pick: {PRICES_PATH} not found; run agent prices-refresh")
    for entry in json.loads(PRICES_PATH.read_text())["data"]:
        if entry["id"] == openrouter_id:
            per_token = entry["pricing"]
            return {
                key: float(Decimal(per_token[openrouter_key]) * 1_000_000)
                for key, openrouter_key in [
                    ("input", "prompt"),
                    ("cached_input", "input_cache_read"),
                    ("cache_write", "input_cache_write"),
                    ("output", "completion"),
                ]
            }
    sys.exit(f"agent pick: {openrouter_id} not in {PRICES_PATH}")


def fzf(rows: str, header: str, pos: int = 1) -> str:
    result = subprocess.run(
        [
            "fzf",
            "--height=~40%",
            "--reverse",
            f"--header={header}",
            "--bind",
            f"load:pos({pos})",
        ],
        input=rows,
        check=False,
        stdout=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(result.returncode)
    return result.stdout.split()[0]


def find(models: list[Model], name: str) -> Model:
    for model in models:
        if model.name == name:
            return model
    raise ConfigError(f"model not available: {name}")
