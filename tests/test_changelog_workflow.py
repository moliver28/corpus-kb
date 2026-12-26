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

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "changelog.yml"
BODY_CAP = 65_536


def _load_workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _pr_step() -> dict:
    steps = _load_workflow()["jobs"]["generate-changelog"]["steps"]
    for step in steps:
        if "Open a pull request" in str(step.get("name", "")):
            return step
    raise AssertionError("pull request step not found in changelog.yml")


def _pr_step_script() -> str:
    return str(_pr_step().get("run", ""))


def _branch_lines() -> list[str]:
    """The workflow's own SAFE_TAG/BRANCH assignment lines, verbatim."""
    lines = [
        line.strip()
        for line in _pr_step_script().splitlines()
        if line.strip().startswith(("SAFE_TAG=", "BRANCH="))
    ]
    assert lines, "the pull request step no longer assigns a branch"
    return lines


_ASSIGNMENT = re.compile(r'^([A-Z_][A-Z0-9_]*)="(.*)"$')
_EXPANSION = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?://([^/}]*)/([^}]*))?\}")


def _expand(raw: str, env: dict[str, str], line: str) -> str:
    """Expand one workflow assignment value (literal + bash replacement)."""

    def _replace(match: re.Match[str]) -> str:
        name, pattern, replacement = match.groups()
        assert name in env, f"undefined variable {name} in {line!r}"
        value = env[name]
        if pattern is None:
            return value
        assert not set(pattern) & set("*?[]"), f"unsupported glob pattern in {line!r}"
        return value.replace(pattern, replacement)

    expanded = _EXPANSION.sub(_replace, raw)
    assert "${" not in expanded, f"unexpanded variable in {line!r}"
    return expanded


def _branch_for(tag: str) -> str:
    """Evaluate the workflow's branch rule for one release tag.

    Pure Python on purpose: shelling this out to ``bash`` broke on the
    Windows runner (git-bash exits 1 on the multiline script there), and
    the contract under test is the transform, not the shell. The input is
    the workflow's own assignment lines, so a changed rule fails here.
    """
    env = {"NEW_TAG": tag}
    for line in _branch_lines():
        match = _ASSIGNMENT.fullmatch(line)
        assert match is not None, f"unsupported branch assignment: {line!r}"
        name, raw = match.groups()
        env[name] = _expand(raw, env, line)
    assert "BRANCH" in env, "BRANCH assignment missing from changelog.yml"
    return env["BRANCH"]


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


def test_fallback_body_caps_at_20000_and_links_the_run_summary() -> None:
    step = _pr_step()
    script = str(step.get("run", ""))
    assert "ISSUE_BODY_CAP=20000" in script
    assert "section truncated" in script
    assert "workflow run summary" in script
    assert "GITHUB_STEP_SUMMARY" in script
    env = step.get("env") or {}
    assert env.get("RUN_URL") == (
        "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"
    )


def test_full_rendered_section_is_published_to_the_step_summary() -> None:
    steps = _load_workflow()["jobs"]["generate-changelog"]["steps"]
    summary = next(
        step
        for step in steps
        if "rendered" in str(step.get("name", "")).lower()
        and "summary" in str(step.get("name", "")).lower()
    )
    script = str(summary.get("run", ""))
    assert "GITHUB_STEP_SUMMARY" in script
    assert "cat /tmp/release-section.md" in script


def test_release_pat_scope_preflight_is_loud_and_skips_without_wedging() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["generate-changelog"]["steps"]
    preflight_idx = next(
        i for i, step in enumerate(steps) if "Check RELEASE_PAT scopes" in str(step.get("name"))
    )
    pr_idx = next(
        i for i, step in enumerate(steps) if "Open a pull request" in str(step.get("name"))
    )
    assert preflight_idx < pr_idx
    preflight = steps[preflight_idx]
    script = str(preflight.get("run", ""))
    assert preflight["id"] == "release_pat_scope"
    assert "https://api.github.com/user" in script
    assert "x-oauth-scopes" in script
    assert "::add-mask::" in script
    assert "contents:write" in script
    assert "pull_requests:write" in script
    assert "owner-side secret change" in script
    assert "can_open_pr=false" in script
    assert "exit 0" in script
    assert steps[pr_idx]["if"] == ("steps.release_pat_scope.outputs.can_open_pr == 'true'")


def test_fallback_body_dry_run_stays_under_the_cap(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip(
            "GitHub Windows runners shim bash through WSL with no distro, "
            "so the subprocess dry-run cannot execute here; the builder is "
            "covered by test_fallback_body_caps_at_20000_and_links_the_run_summary"
        )
    if shutil.which("bash") is None:
        pytest.skip("bash unavailable")
    script = _pr_step_script()
    start = script.index('if [[ -n "${ISSUE_REASON}" ]]; then')
    end = script.index("PR_NUM=", start)
    block = script[start:end]
    pr_dir = tmp_path / "changelog-pr"
    pr_dir.mkdir()
    section_path = tmp_path / "release-section.md"
    section = "## v9.9.9\n\n" + "\n".join(f"- change {i} " + "x" * 40 for i in range(1200))
    section_path.write_text(section + "\n", encoding="utf-8")
    assert section_path.stat().st_size > 20000
    block = block.replace("/tmp/changelog-pr", str(pr_dir)).replace(
        "/tmp/release-section.md", str(section_path)
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        '#!/bin/sh\nwhile [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--body-file" ]; then cp "$2" "$CAPTURE_BODY"; fi\n'
        "  shift\ndone\necho https://example.test/issues/1\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    run_url = "https://github.com/owner/repo/actions/runs/123"
    env = {
        **os.environ,
        "NEW_TAG": "v9.9.9",
        "ISSUE_REASON": "pull request creation failed",
        "RUN_URL": run_url,
        "CAPTURE_BODY": str(tmp_path / "issue-body.md"),
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
    }
    result = subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + block],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    body = (tmp_path / "issue-body.md").read_text(encoding="utf-8")
    assert len(body.encode("utf-8")) <= 20000
    assert "section truncated" in body
    assert run_url in body
    assert "change 1199" not in body
