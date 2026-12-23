"""The ``corpus-kb update --upgrade`` step executor (W5-b).

Execution honesty is the contract under test:

- The editable flavor refuses on a dirty worktree before any command.
- The compose flavor refuses: its steps recreate the container that
  runs this command.
- A failing step stops the sequence with the typed failure.
- A clean run reports every step in order and refreshes the import
  caches after each replaced install (the mid-process guard).
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from corpus_kb._setup.update_exec import (
    UpgradeReport,
    checkout_root,
    exec_argv,
    execute_upgrade_steps,
    run_command,
    worktree_dirty,
)
from corpus_kb._setup.update_flavor import InstallFlavor
from corpus_kb._setup.update_plan import build_plan
from corpus_kb.errors import ConfigError, ConflictError, DependencyMissingError


class _RecordingRunner:
    """The command-runner double: records (argv, cwd), answers queued codes."""

    def __init__(self, codes: list[int] | None = None) -> None:
        self.calls: list[tuple[list[str], Path]] = []
        self._codes = list(codes or [])

    def __call__(self, argv: Sequence[str], cwd: Path) -> int:
        self.calls.append((list(argv), cwd))
        return self._codes.pop(0) if self._codes else 0


def _clean_root(tmp_path: Path):
    return lambda: tmp_path


def test_editable_runs_the_plan_in_the_checkout(tmp_path: Path) -> None:
    runner = _RecordingRunner()
    plan = build_plan(InstallFlavor.EDITABLE)
    report = execute_upgrade_steps(
        plan,
        runner=runner,
        root_probe=_clean_root(tmp_path),
        dirty_probe=lambda _root: False,
    )
    assert [argv for argv, _cwd in runner.calls] == [
        exec_argv(step.command) for step in plan.upgrade_steps
    ]
    assert all(cwd == tmp_path for _argv, cwd in runner.calls)
    assert isinstance(report, UpgradeReport)
    assert [outcome.returncode for outcome in report.outcomes] == [0, 0]
    assert report.to_dict()["steps"][0]["command"] == "git pull --ff-only"


def test_editable_dirty_worktree_refuses_before_any_command(tmp_path: Path) -> None:
    runner = _RecordingRunner()
    with pytest.raises(ConflictError):
        execute_upgrade_steps(
            build_plan(InstallFlavor.EDITABLE),
            runner=runner,
            root_probe=_clean_root(tmp_path),
            dirty_probe=lambda _root: True,
        )
    assert runner.calls == []


def test_editable_without_a_checkout_refuses() -> None:
    runner = _RecordingRunner()
    with pytest.raises(ConfigError):
        execute_upgrade_steps(
            build_plan(InstallFlavor.EDITABLE),
            runner=runner,
            root_probe=lambda: None,
        )
    assert runner.calls == []


def test_editable_unreadable_worktree_state_refuses(tmp_path: Path) -> None:
    """Fail closed: a check that cannot answer is not a clean answer."""
    runner = _RecordingRunner()
    with pytest.raises(ConfigError):
        execute_upgrade_steps(
            build_plan(InstallFlavor.EDITABLE),
            runner=runner,
            root_probe=_clean_root(tmp_path),
            dirty_probe=lambda _root: None,
        )
    assert runner.calls == []


def test_compose_refuses_to_recreate_its_own_container() -> None:
    runner = _RecordingRunner()
    with pytest.raises(ConfigError) as excinfo:
        execute_upgrade_steps(build_plan(InstallFlavor.COMPOSE), runner=runner)
    assert "container" in str(excinfo.value)
    assert runner.calls == []


def test_a_failing_step_stops_the_sequence() -> None:
    runner = _RecordingRunner(codes=[1])
    with pytest.raises(DependencyMissingError) as excinfo:
        execute_upgrade_steps(build_plan(InstallFlavor.PIPX), runner=runner)
    assert "pipx upgrade corpus-kb" in str(excinfo.value)
    assert len(runner.calls) == 1


def test_pip_steps_run_through_the_running_interpreter() -> None:
    argv = exec_argv("pip install -e .")
    assert argv[0] == sys.executable
    assert argv[1:3] == ["-m", "pip"]
    assert argv[3:] == ["install", "-e", "."]


def test_non_pip_commands_keep_their_argv() -> None:
    assert exec_argv("git pull --ff-only") == ["git", "pull", "--ff-only"]


def test_each_successful_step_refreshes_the_import_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(importlib, "invalidate_caches", lambda: seen.append("refresh"))
    execute_upgrade_steps(
        build_plan(InstallFlavor.EDITABLE),
        runner=_RecordingRunner(),
        root_probe=_clean_root(tmp_path),
        dirty_probe=lambda _root: False,
    )
    assert seen == ["refresh", "refresh"], "one refresh after each replacing step"


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_checkout_root_finds_the_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git("init", cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    assert checkout_root() == tmp_path.resolve()


def test_checkout_root_answers_none_outside_a_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert checkout_root() is None


def test_worktree_dirty_sees_an_untracked_file(tmp_path: Path) -> None:
    _git("init", cwd=tmp_path)
    assert worktree_dirty(tmp_path) is False
    (tmp_path / "new.txt").write_text("x", encoding="utf-8")
    assert worktree_dirty(tmp_path) is True


def test_run_command_returns_the_exit_code(tmp_path: Path) -> None:
    assert run_command([sys.executable, "-c", "raise SystemExit(3)"], tmp_path) == 3


def test_run_command_names_a_missing_binary(tmp_path: Path) -> None:
    with pytest.raises(DependencyMissingError):
        run_command(["corpus-kb-no-such-command"], tmp_path)
