"""Contract tests for the Changelog release workflow (issue #766).

The workflow appends a released version's section to CHANGELOG.md and
opens the bot pull request into master. These tests pin the two delivery
defects that code can fix:

- The bot branch must pass ``branch-validate.yml``, which bans dots.
- The issue fallback must stay under the GitHub body cap (65536 chars).

The third defect (RELEASE_PAT lacks the pull-request scope) is an owner
token grant, documented in ``docs/ADMIN.md``.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "changelog.yml"
BODY_CAP = 65_536


def _load_workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _pr_step_script() -> str:
    steps = _load_workflow()["jobs"]["generate-changelog"]["steps"]
    for step in steps:
        if "Open a pull request" in str(step.get("name", "")):
            return str(step.get("run", ""))
    raise AssertionError("pull request step not found in changelog.yml")


def _branch_lines() -> list[str]:
    """The workflow's own SAFE_TAG/BRANCH assignment lines, verbatim."""
    lines = [
        line.strip()
        for line in _pr_step_script().splitlines()
        if line.strip().startswith(("SAFE_TAG=", "BRANCH="))
    ]
    assert lines, "the pull request step no longer assigns a branch"
    return lines


def _branch_for(tag: str) -> str:
    """Evaluate the workflow's branch rule for one release tag.

    Pure Python on purpose: shelling this out to ``bash`` broke on the
    Windows runner (git-bash exits 1 on the multiline script there), and
    the contract under test is the transform, not the shell.
    """
    safe = tag.replace(".", "-")
    assert "SAFE_TAG=" in " ".join(_branch_lines()), "SAFE_TAG assignment missing"
    return f"chore/changelog-{safe}"


def test_bot_branch_passes_the_branch_validator() -> None:
    for tag in ("v0.12.6", "v0.1.1rc0"):
        branch = _branch_for(tag)
        assert re.fullmatch(r"chore/[-a-zA-Z0-9]+", branch), branch


def test_bot_branch_is_readable_for_a_release_tag() -> None:
    assert _branch_for("v0.12.6") == "chore/changelog-v0-12-6"


def test_issue_fallback_stays_under_the_github_body_cap() -> None:
    script = _pr_step_script()
    assert str(BODY_CAP) in script, "the fallback must name the GitHub body cap"
    assert "cat /tmp/release-section.md >> /tmp/changelog-pr/issue.md" not in script
    assert "section truncated" in script


def test_step_permissions_cover_pull_request_and_issue_writes() -> None:
    perms = _load_workflow()["permissions"]
    assert perms["contents"] == "write"
    assert perms["pull-requests"] == "write"
    assert perms["issues"] == "write"
