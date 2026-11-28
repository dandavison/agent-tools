"""~/.config/agent-models.toml: models, and the harnesses, profiles, accounts and
identities they run under.

A harness is a coding agent program (claude, codex, agy, pi). A model runs on one
harness. A profile is a harness with its own config dir, set by the profile's env;
it holds the harness's login, so at any time it is logged in to one of its accounts.
An account is a provider's credential with a kind of billing; one account can be
used by several profiles. An identity (work, personal) is chosen by the repo's
directory and uses one profile per harness.
"""

import os
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PATH = Path(os.environ.get("AGENT_MODELS", "~/.config/agent-models.toml")).expanduser()

BILLINGS = ("subscription", "api", "cloud")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Account:
    name: str
    provider: str
    billing: str
    # The provider's id for the organization, which a harness can check its login
    # against.
    org: str | None = None


@dataclass(frozen=True)
class Profile:
    name: str
    harness: str
    accounts: tuple[Account, ...] = ()
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Identity:
    name: str
    paths: tuple[Path, ...]
    profiles: tuple[Profile, ...]
    instructions: tuple[Path, ...] = ()

    def profile(self, harness: str) -> Profile:
        for profile in self.profiles:
            if profile.harness == harness:
                return profile
        raise ConfigError(
            f"the {self.name} identity has no {harness} profile"
            f" (see [identities.{self.name}] in {PATH})"
        )


@dataclass(frozen=True)
class Model:
    name: str
    harness: str
    id: str
    efforts: tuple[str, ...] = ()
    effort: str | None = None
    health: str | None = None
    openrouter: str | None = None


@dataclass(frozen=True)
class Config:
    models: tuple[Model, ...]
    identities: dict[str, Identity]

    def identity(
        self, flag: str | None, anywhere: bool, default: str | None
    ) -> Identity:
        """The identity whose paths contain the repo's main checkout.

        A flag must agree with it unless `anywhere`; where no identity's paths match,
        the flag, else `default`, chooses.
        """
        if flag and anywhere:
            return self._named(flag)
        checkout = main_checkout()
        matched = next(
            (
                identity.name
                for identity in self.identities.values()
                for path in identity.paths
                if is_within(checkout, path)
            ),
            None,
        )
        if flag and matched and flag != matched:
            raise ConfigError(
                f"{checkout} is in the {matched} identity's paths, not {flag}'s"
                f" (see [identities] in {PATH.name})"
            )
        name = flag or matched or default
        if not name:
            raise ConfigError(
                f"{checkout} is in no identity's paths; pass -p (personal) or -w"
                f" (work), or add it to [identities] in {PATH.name}"
            )
        return self._named(name)

    def identity_for(self, cwd: Path | None = None) -> Identity | None:
        """The identity whose paths contain the repo's main checkout, or None."""
        checkout = main_checkout(cwd)
        return next(
            (
                identity
                for identity in self.identities.values()
                for path in identity.paths
                if is_within(checkout, path)
            ),
            None,
        )

    def _named(self, name: str) -> Identity:
        if name not in self.identities:
            raise ConfigError(f"no identity {name} in {PATH}")
        return self.identities[name]


def load(path: Path = PATH) -> Config:
    data = tomllib.loads(path.read_text())
    accounts = {
        name: _account(name, settings)
        for name, settings in data.get("accounts", {}).items()
    }
    profiles = {
        name: _profile(name, settings, accounts)
        for name, settings in data.get("profiles", {}).items()
    }
    identities = {
        name: _identity(name, settings, profiles)
        for name, settings in data.get("identities", {}).items()
    }
    return Config(tuple(_model(m) for m in data["models"]), identities)


def _account(name: str, settings: dict[str, Any]) -> Account:
    billing = settings["billing"]
    if billing not in BILLINGS:
        raise ConfigError(
            f"account {name}: billing is one of {', '.join(BILLINGS)}, not {billing}"
        )
    return Account(name, settings["provider"], billing, settings.get("org"))


def _profile(
    name: str, settings: dict[str, Any], accounts: dict[str, Account]
) -> Profile:
    for account in settings.get("accounts", []):
        if account not in accounts:
            raise ConfigError(f"profile {name}: no account {account}")
    return Profile(
        name,
        settings["harness"],
        tuple(accounts[a] for a in settings.get("accounts", [])),
        {k: str(Path(v).expanduser()) for k, v in settings.get("env", {}).items()},
    )


def _identity(
    name: str, settings: dict[str, Any], profiles: dict[str, Profile]
) -> Identity:
    for profile in settings.get("profiles", []):
        if profile not in profiles:
            raise ConfigError(f"identity {name}: no profile {profile}")
    chosen = tuple(profiles[p] for p in settings.get("profiles", []))
    harnesses = [p.harness for p in chosen]
    if duplicated := {h for h in harnesses if harnesses.count(h) > 1}:
        raise ConfigError(
            f"identity {name}: more than one profile for {', '.join(sorted(duplicated))}"
        )
    return Identity(
        name,
        tuple(Path(p).expanduser().resolve() for p in settings.get("paths", [])),
        chosen,
        tuple(Path(p).expanduser() for p in settings.get("instructions", [])),
    )


def _model(settings: dict[str, Any]) -> Model:
    model = Model(
        settings["name"],
        settings["harness"],
        settings["model"],
        tuple(settings.get("efforts", [])),
        settings.get("effort"),
        settings.get("health"),
        settings.get("openrouter"),
    )
    if model.effort and model.effort not in model.efforts:
        raise ConfigError(
            f"{model.name} default effort {model.effort} is not in its efforts"
        )
    return model


def main_checkout(cwd: Path | None = None) -> Path:
    """The parent of the repo's git common dir, so that a worktree counts as its repo;
    for a submodule, its own checkout. The directory itself outside a repo."""
    target = cwd or Path.cwd()
    result = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=target,
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode != 0:
        return target.resolve()
    common_dir = Path(result.stdout.strip()).resolve()
    # A submodule's git dir is under the superproject's .git/modules; its config holds the
    # path to the submodule's checkout.
    worktree = subprocess.run(
        ["git", "config", "--file", str(common_dir / "config"), "core.worktree"],
        capture_output=True,
        check=False,
        text=True,
    ).stdout.strip()
    return (common_dir / worktree).resolve() if worktree else common_dir.parent


def is_within(path: Path, dir: Path) -> bool:
    return path == dir or dir in path.parents
