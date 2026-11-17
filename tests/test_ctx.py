"""Tests for agent ctx, using fake gh, agent sessions, slack-fetch, notion-fetch, tracecli and
Anthropic API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    # At run time `conftest` is tests/sessions/conftest.py, which is on the path.
    from conftest import FakeAnthropic

pytestmark = pytest.mark.usefixtures("no_anthropic_credentials")

AGENT = Path(sys.executable).parent / "agent"

SLACK_URL = "https://temporaltechnologies.slack.com/archives/C07ABC/p1728000000000000"
NOTION_URL = "https://app.notion.com/p/temporalio/Streaming-Blueprint-4058fc56773880cbbb2cc31c573ab3d3"
ISSUE_URL = "https://github.com/temporalio/dandavison-log/issues/212"

ISSUE = {
    "title": "Batch cancel",
    "created_at": "2026-10-01T09:00:00Z",
    "body": "# Plan\nbody\n```\n# not a heading\n```",
}
COMMENTS = [
    {
        "id": 1001,
        "user": {"login": "dandavison"},
        "created_at": "2026-10-02T09:00:00Z",
        "body": "first comment",
    },
    {
        "id": 1002,
        "user": {"login": "moe"},
        "created_at": "2026-10-03T09:00:00Z",
        "body": "second comment",
    },
]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Fake gh serves issue 212 of the log repo; the other fake resolvers print a
    heading containing their argv, then a code block."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ["agent", "slack-fetch", "notion-fetch", "tracecli"]:
        (bin_dir / tool).write_text(
            "#!/usr/bin/env bash\n"
            f'echo "# {tool} $*"\n'
            'echo "body"\n'
            "echo '```'\n"
            "echo '# not a heading'\n"
            "echo '```'\n"
        )
        (bin_dir / tool).chmod(0o755)
    api = tmp_path / "api" / "repos" / "temporalio" / "dandavison-log" / "issues"
    api.mkdir(parents=True)
    (api / "212.json").write_text(json.dumps(ISSUE))
    (api / "212-comments.json").write_text(json.dumps([COMMENTS]))
    (bin_dir / "gh").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{bin_dir}/gh.calls"\n'
        'path="${@: -1}"\n'
        f'cat "{tmp_path}/api/${{path%/comments}}$([[ $path == */comments ]] && echo -comments).json"\n'
    )
    (bin_dir / "gh").chmod(0o755)
    return tmp_path


def ctx(
    home: Path, *args: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(AGENT), "ctx", *args],
        capture_output=True,
        check=False,
        text=True,
        cwd=cwd or home,
        env={**os.environ, "PATH": f"{home / 'bin'}:{os.environ['PATH']}"},
    )


def test_sources_are_included_raw_in_order_after_a_manifest(home: Path) -> None:
    result = ctx(
        home, "--purpose", "implement batch cancel", "issue:212", "session:7e90"
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "implement batch cancel" in out
    manifest = out.index("| issue:212 | raw |")
    assert manifest < out.index("| session:7e90 | raw |")
    issue = out.index("## issue:212\n")
    session = out.index("## session:7e90\n")
    assert manifest < issue < out.index("### Batch cancel\n") < session
    assert session < out.index("### agent sessions cat 7e90\n")


def test_an_issue_says_which_repo_it_is_from(home: Path) -> None:
    result = ctx(home, "issue:212")
    assert result.returncode == 0, result.stderr
    assert f"number: 212\nurl: {ISSUE_URL}\n" in result.stdout


def test_headings_are_demoted_outside_code_blocks(home: Path) -> None:
    result = ctx(home, "issue:212")
    assert result.returncode == 0, result.stderr
    assert "\n### Plan\n" in result.stdout
    assert "\n# not a heading\n" in result.stdout


@pytest.mark.parametrize(
    "source, heading",
    [
        (SLACK_URL, f"slack-fetch {SLACK_URL}"),
        (f"slack:{SLACK_URL}", f"slack-fetch {SLACK_URL}"),
        (NOTION_URL, f"notion-fetch {NOTION_URL}"),
        (f"notion:{NOTION_URL}", f"notion-fetch {NOTION_URL}"),
        ("meeting:budget review", "tracecli transcript budget review"),
    ],
)
def test_source_is_resolved_by_its_tool(home: Path, source: str, heading: str) -> None:
    result = ctx(home, source)
    assert result.returncode == 0, result.stderr
    assert f"\n### {heading}\n" in result.stdout


@pytest.mark.parametrize("source", ["issue:212", ISSUE_URL, f"issue:{ISSUE_URL}"])
def test_issue_is_its_body_then_each_comment_with_its_id(
    home: Path, source: str
) -> None:
    result = ctx(home, source)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert out.index("### Batch cancel\n") < out.index("\nbody\n")
    first = out.index("@dandavison on 2026-10-02T09:00:00Z (issuecomment-1001)\n")
    second = out.index("@moe on 2026-10-03T09:00:00Z (issuecomment-1002)\n")
    assert out.index("\nbody\n") < first < out.index("first comment") < second
    assert second < out.index("second comment")


@pytest.mark.parametrize(
    "source", ["issue:212#issuecomment-1002", f"{ISSUE_URL}#issuecomment-1002"]
)
def test_issue_comment_source_is_that_comment_alone(home: Path, source: str) -> None:
    result = ctx(home, source)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"| {source} | raw |" in out
    assert "### Batch cancel\n" in out
    assert "(issuecomment-1002)" in out and "second comment" in out
    assert "\nbody\n" not in out
    assert "first comment" not in out and "issuecomment-1001" not in out


def test_issue_with_exclusions_omits_those_comments(home: Path) -> None:
    result = ctx(home, "issue:212 exclude=issuecomment-1002")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "| issue:212 exclude=issuecomment-1002 | raw |" in out
    assert "\nbody\n" in out and "first comment" in out
    assert "second comment" not in out and "(issuecomment-1002)" not in out


def test_excluding_several_comments(home: Path) -> None:
    result = ctx(home, "issue:212 exclude=issuecomment-1001,issuecomment-1002")
    assert result.returncode == 0, result.stderr
    assert "first comment" not in result.stdout
    assert "second comment" not in result.stdout


@pytest.mark.parametrize(
    "source",
    [
        "issue:212#issuecomment-9999",
        "issue:212 exclude=issuecomment-9999",
        "issue:212 exclude=1001",
        "issue:212 whole=yes",
        "issue:212#issuecomment-1001 exclude=issuecomment-1002",
    ],
)
def test_comment_selection_that_matches_nothing_is_rejected(
    home: Path, source: str
) -> None:
    result = ctx(home, source)
    assert result.returncode != 0
    assert result.stdout == ""
    assert source in result.stderr


@pytest.mark.parametrize(
    "source, argv",
    [
        ("session:7e90", "cat 7e90"),
        ("session:7e90 --whole", "cat 7e90 --whole"),
        ("session:7e90 --tools --whole", "cat 7e90 --tools --whole"),
        ("session:7e90@9f3c", "cat 7e90@9f3c --upto"),
    ],
)
def test_session_source_is_read_by_agent_sessions_cat(
    home: Path, source: str, argv: str
) -> None:
    result = ctx(home, source)
    assert result.returncode == 0, result.stderr
    assert f"| {source} | raw |" in result.stdout
    assert f"\n### agent sessions {argv}\n" in result.stdout


def test_unknown_session_option_is_rejected(home: Path) -> None:
    result = ctx(home, "session:7e90 --last")
    assert result.returncode != 0
    assert "session:7e90 --last" in result.stderr


def test_path_source_includes_each_matching_file(home: Path) -> None:
    (home / "notes").mkdir()
    (home / "notes" / "a.md").write_text("# A\nalpha\n")
    (home / "notes" / "b.md").write_text("bravo\n")
    result = ctx(home, "path:notes/*.md")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert out.index("### notes/a.md\n") < out.index("#### A\nalpha\n")
    assert out.index("alpha") < out.index("### notes/b.md\n") < out.index("bravo")


def git_repo(home: Path) -> tuple[Path, str]:
    """A repo whose first commit is returned; a later commit and the working tree both
    change notes/a.md, so reading either shows as `changed`."""
    repo = home / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    repo.mkdir()
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    for path, text in {
        "notes/a.md": "# A\nalpha\n",
        "notes/b.md": "bravo\n",
        "notes/deep/c.md": "charlie\n",
        "top.md": "top\n",
    }.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "first"], check=True)
    first = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "notes" / "a.md").write_text("changed\n")
    subprocess.run([*git, "commit", "-qam", "second"], check=True)
    (repo / "notes" / "a.md").write_text("changed again\n")
    return repo, first


def test_git_source_includes_each_matching_file_at_the_revision(home: Path) -> None:
    _, first = git_repo(home)
    result = ctx(home, f"git:repo@{first}:notes/*.md")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert out.index("### notes/a.md\n") < out.index("#### A\nalpha\n")
    assert out.index("alpha") < out.index("### notes/b.md\n") < out.index("bravo")
    assert "changed" not in out
    assert "charlie" not in out
    assert "top" not in out


def test_git_source_says_which_commit_a_revision_resolved_to(home: Path) -> None:
    repo, _ = git_repo(home)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "main"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    result = ctx(home, "git:repo@main:notes/a.md")
    assert result.returncode == 0, result.stderr
    assert f"Commit: {head}\n" in result.stdout
    assert "\nchanged\n" in result.stdout


def test_git_source_double_star_matches_any_depth(home: Path) -> None:
    git_repo(home)
    result = ctx(home, "git:repo@main:notes/**/*.md")
    assert result.returncode == 0, result.stderr
    assert "### notes/b.md\n" in result.stdout
    assert "### notes/deep/c.md\n" in result.stdout
    assert "top" not in result.stdout


@pytest.mark.parametrize(
    "source",
    ["git:repo@main:nothing/*.md", "git:repo@no-such-rev:notes/*.md", "git:repo"],
)
def test_git_source_that_reads_nothing_is_rejected(home: Path, source: str) -> None:
    git_repo(home)
    result = ctx(home, source)
    assert result.returncode != 0
    assert result.stdout == ""
    assert source in result.stderr


def test_manifest_reports_tokens_against_budget(home: Path) -> None:
    result = ctx(home, "--budget", "1000", "issue:212")
    assert result.returncode == 0, result.stderr
    assert "/ 1000" in result.stdout


def test_over_budget_fails_with_manifest_and_no_output(home: Path) -> None:
    result = ctx(home, "--budget", "5", "issue:212", "session:7e90")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "| issue:212 | raw |" in result.stderr
    assert "/ 5" in result.stderr


def test_without_credentials_tokens_are_estimated_as_characters_over_2_6(
    home: Path,
) -> None:
    (home / "big.md").write_text("x" * 2600)
    # The source is the file with a heading: 2611 characters.
    result = ctx(home, "--budget", "1004", "path:big.md")
    assert result.returncode == 0, result.stderr
    assert "| path:big.md | raw | 1004 |" in result.stdout
    assert (
        "\nTotal: 1004 / 1004 tokens (estimated as characters / 2.6).\n"
        in result.stdout
    )
    assert "estimated as characters / 2.6" in result.stderr
    over = ctx(home, "--budget", "1003", "path:big.md")
    assert over.returncode != 0
    assert over.stdout == ""


def test_with_credentials_each_source_is_counted_by_the_api(
    home: Path, anthropic_api: FakeAnthropic
) -> None:
    (home / "a.md").write_text("alpha\n")
    (home / "b.md").write_text("bravo bravo\n")
    result = ctx(home, "path:a.md", "path:b.md")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert [r["model"] for r in anthropic_api.requests] == ["claude-opus-5-5"] * 2
    counted = [r["messages"][0]["content"] for r in anthropic_api.requests]
    [a] = [text for text in counted if "alpha" in text]
    [b] = [text for text in counted if "bravo" in text]
    assert f"| path:a.md | raw | {len(a)} |" in result.stdout
    assert f"| path:b.md | raw | {len(b)} |" in result.stdout
    assert (
        f"\nTotal: {len(a) + len(b)} tokens (counted with claude-opus-5-5).\n"
        in result.stdout
    )


def test_with_credentials_the_budget_applies_to_counted_tokens(
    home: Path, anthropic_api: FakeAnthropic
) -> None:
    """The fake API counts a token per character, which exceeds a budget that an estimate
    would not."""
    (home / "a.md").write_text("alpha\n")
    result = ctx(home, "--budget", "10", "path:a.md")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "/ 10 tokens (counted with claude-opus-5-5)" in result.stderr


def test_sources_are_counted_concurrently(
    home: Path, anthropic_api: FakeAnthropic
) -> None:
    anthropic_api.barrier = threading.Barrier(2, timeout=5)
    (home / "a.md").write_text("alpha\n")
    (home / "b.md").write_text("bravo\n")
    result = ctx(home, "path:a.md", "path:b.md")
    assert result.returncode == 0, result.stderr
    assert len(anthropic_api.requests) == 2


def test_a_counting_failure_fails_with_no_output(
    home: Path, anthropic_api: FakeAnthropic
) -> None:
    anthropic_api.status = 500
    result = ctx(home, "issue:212")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "fake failure 500" in result.stderr


def test_unknown_scheme_is_rejected(home: Path) -> None:
    result = ctx(home, "nope:1")
    assert result.returncode != 0
    assert "nope:1" in result.stderr


def test_failing_resolver_fails_and_names_the_source(home: Path) -> None:
    (home / "bin" / "tracecli").write_text("#!/usr/bin/env bash\nexit 3\n")
    result = ctx(home, "issue:212", "meeting:standup")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "meeting:standup" in result.stderr


RECIPE = '''
purpose = """
Implement batch cancel. First state your understanding and open questions.
"""
budget = 1000
provenance = "issue:212 was re-read on 2026-10-18; it holds no excluded material."

[[sources]]
uri = "issue:212 exclude=issuecomment-1002"
provenance = "issuecomment-1002 is by Moe."

[[sources]]
uri = "session:7e90 --whole"

[[sources]]
uri = "path:notes/*.md"

[[exclusions]]
what = "Anything Moe said or wrote"
reason = "B must design independently of Moe's prototype."
'''


def write_recipe(home: Path, text: str = RECIPE) -> Path:
    recipes = home / "recipes"
    recipes.mkdir(exist_ok=True)
    (recipes / "notes").mkdir(exist_ok=True)
    (recipes / "notes" / "a.md").write_text("alpha\n")
    path = recipes / "batch-cancel.toml"
    path.write_text(text)
    return path


def test_recipe_builds_its_sources_with_purpose_and_exclusions(home: Path) -> None:
    result = ctx(home, str(write_recipe(home)))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    purpose = out.index("Implement batch cancel. First state your understanding")
    exclusion = out.index("Anything Moe said or wrote")
    assert "B must design independently of Moe's prototype." in out
    manifest = out.index("| issue:212 exclude=issuecomment-1002 | raw |")
    assert purpose < exclusion < manifest
    assert manifest < out.index("| session:7e90 --whole | raw |")
    assert "/ 1000" in out
    assert "first comment" in out and "second comment" not in out
    assert "\n### agent sessions cat 7e90 --whole\n" in out


def test_recipe_context_says_which_recipe_and_commit_built_it(home: Path) -> None:
    """So a session's transcript records where its context came from."""
    recipe = write_recipe(home)
    git = ["git", "-C", str(recipe.parent), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "recipe"], check=True)
    commit = subprocess.run(
        [*git, "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    result = ctx(home, str(recipe))
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"# Context\n\nRecipe: {recipe} @ {commit}\n\n")


def test_an_uncommitted_recipe_says_so(home: Path) -> None:
    recipe = write_recipe(home)
    result = ctx(home, str(recipe))
    assert result.stdout.startswith(
        f"# Context\n\nRecipe: {recipe} (not committed)\n\n"
    )


def test_recipe_paths_are_relative_to_the_recipe(home: Path) -> None:
    recipe = write_recipe(home)
    result = ctx(home, str(recipe), cwd=home / "bin")
    assert result.returncode == 0, result.stderr
    assert "\nalpha\n" in result.stdout


def test_recipe_provenance_is_not_given_to_the_agent(home: Path) -> None:
    result = ctx(home, str(write_recipe(home)))
    assert result.returncode == 0, result.stderr
    assert "re-read on 2026-10-18" not in result.stdout
    assert "issuecomment-1002 is by Moe." not in result.stdout


def test_same_recipe_builds_same_context(home: Path) -> None:
    recipe = str(write_recipe(home))
    assert ctx(home, recipe).stdout == ctx(home, recipe).stdout


def test_recipe_over_budget_fails(home: Path) -> None:
    recipe = write_recipe(home, RECIPE.replace("budget = 1000", "budget = 5"))
    result = ctx(home, str(recipe))
    assert result.returncode != 0
    assert result.stdout == ""
    assert "/ 5" in result.stderr


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.replace("budget = 1000", ""),
        lambda r: r.replace('purpose = """', 'aim = """'),
        lambda r: r.replace('provenance = "issue:212 was', 'notes = "issue:212 was'),
        lambda r: r.replace('reason = "B must', 'why = "B must'),
        lambda r: r.replace("[[sources]]", "[[source]]"),
        lambda r: r + '\nunknown = "x"\n',
    ],
)
def test_malformed_recipe_is_rejected(home: Path, edit) -> None:
    recipe = write_recipe(home, edit(RECIPE))
    result = ctx(home, str(recipe))
    assert result.returncode != 0
    assert result.stdout == ""
    assert "batch-cancel.toml" in result.stderr


def test_recipe_cannot_be_combined_with_other_sources(home: Path) -> None:
    result = ctx(home, str(write_recipe(home)), "issue:212")
    assert result.returncode != 0
    assert result.stdout == ""
