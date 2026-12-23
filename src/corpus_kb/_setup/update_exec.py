"""Execute the planned upgrade steps for ``corpus-kb update`` (W5-b).

The plan names the commands (``update_plan.py``); this module runs them.
Two guards come from the daemon updater (``scripts/update-daemon.sh``):

- Dirty worktree: the editable flavor pulls with ``git pull --ff-only``,
  so uncommitted changes refuse before any command can lose them.
- Mid-process replace: the compose flavor runs INSIDE the app container,
  so its steps would recreate the container that runs this command. It
  refuses, and the host runs those steps. For the pip-family flavors the
  caller stops after the steps: the install may hold new code, and the
  database half must run in a fresh process, never in this one.

The command runner, checkout probe, and dirty probe are injectable, so
the guard table runs hermetically (``tests/test_update_exec.py``).
"""

from __future__ import annotations

import importlib
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from corpus_kb._setup.update_flavor import InstallFlavor
from corpus_kb._setup.update_plan import UpdatePlan
from corpus_kb.errors import ConfigError, ConflictError, DependencyMissingError

#: One command argv plus its working directory -> the process exit code.
CommandRunner = Callable[[Sequence[str], Path], int]
#: -> the git checkout root around the working directory, or None.
RootProbe = Callable[[], Path | None]
#: Checkout root -> True (changes), False (clean), None (cannot answer).
DirtyProbe = Callable[[Path], bool | None]


@dataclass(frozen=True)
class StepOutcome:
    """One upgrade step that ran, with its exit code."""

    label: str
    command: str
    returncode: int

    def to_dict(self) -> dict[str, object]:
        """The ``--json`` payload for one step."""
        return {"label": self.label, "command": self.command, "returncode": self.returncode}


@dataclass(frozen=True)
class UpgradeReport:
    """The upgrade steps that ran, in plan order."""

    outcomes: tuple[StepOutcome, ...]

    def to_dict(self) -> dict[str, object]:
        """The ``--json`` payload for the upgrade block."""
        return {"steps": [outcome.to_dict() for outcome in self.outcomes]}


def exec_argv(command: str) -> list[str]:
    """The argv to run for one plan command.

    The plan keeps a plain display string. The pip steps run through the
    running interpreter (``python -m pip``), so they change the
    environment that runs the update, never another pip on PATH.
    """
    argv = shlex.split(command)
    if argv[:1] == ["pip"]:
        return [sys.executable, "-m", "pip", *argv[1:]]
    return argv


def run_command(argv: Sequence[str], cwd: Path) -> int:
    """Run one upgrade command in a child process; return its exit code."""
    try:
        return subprocess.run(list(argv), cwd=cwd, check=False).returncode
    except OSError as exc:
        raise DependencyMissingError(
            f"Cannot run the upgrade command {argv[0]!r}: {exc}",
            remediation="Install the named command. Then run the update again.",
        ) from exc


def checkout_root() -> Path | None:
    """The git checkout root around the working directory, or None."""
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    root = probe.stdout.strip()
    if probe.returncode != 0 or not root:
        return None
    return Path(root)


def worktree_dirty(root: Path) -> bool | None:
    """Answer whether ``root`` has changes: True, False, or None.

    None means git cannot answer (missing binary, unreadable repo), and
    the caller treats it as a refusal, never as a clean tree.
    """
    try:
        probe = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if probe.returncode != 0:
        return None
    return bool(probe.stdout.strip())


def _guarded_workdir(
    plan: UpdatePlan,
    root_probe: RootProbe,
    dirty_probe: DirtyProbe,
) -> Path:
    """The working directory for the steps, after the guards pass."""
    if plan.flavor is InstallFlavor.COMPOSE:
        raise ConfigError(
            "The compose steps would recreate the app container that runs this command.",
            remediation="Run the compose steps on the host. Then run corpus-kb update again.",
        )
    if plan.flavor is not InstallFlavor.EDITABLE:
        return Path.cwd()
    root = root_probe()
    if root is None:
        raise ConfigError(
            "No git checkout was found around this directory.",
            remediation="Run the update from the checkout. Or run the steps yourself.",
        )
    dirty = dirty_probe(root)
    if dirty is None:
        raise ConfigError(
            "The worktree check could not answer. The update refuses to guess.",
            remediation="Check that git works in the checkout. Then run the update again.",
        )
    if dirty:
        raise ConflictError(
            "The checkout has uncommitted changes. The update refuses to pull over them.",
            remediation="Commit or stash the changes. Then run the update again.",
        )
    return root


def execute_upgrade_steps(
    plan: UpdatePlan,
    *,
    runner: CommandRunner | None = None,
    root_probe: RootProbe | None = None,
    dirty_probe: DirtyProbe | None = None,
) -> UpgradeReport:
    """Run the plan's upgrade steps in order, behind the guards.

    Refuses with a typed error before any command when a guard fails.
    Stops at the first failing step. After the last step the install may
    hold new code, so the caller must not continue this process.
    """
    workdir = _guarded_workdir(
        plan,
        root_probe if root_probe is not None else checkout_root,
        dirty_probe if dirty_probe is not None else worktree_dirty,
    )
    run = runner if runner is not None else run_command
    outcomes: list[StepOutcome] = []
    for step in plan.upgrade_steps:
        returncode = run(exec_argv(step.command), workdir)
        outcomes.append(StepOutcome(step.label, step.command, returncode))
        if returncode != 0:
            raise DependencyMissingError(
                f"The upgrade step failed: {step.command} (exit {returncode}).",
                remediation="Fix the command's error above. Then run the update again.",
            )
        # Mid-process replace guard: pip may have landed new
        # distributions, so refresh the finders before anything else
        # imports from the replaced install.
        importlib.invalidate_caches()
    return UpgradeReport(tuple(outcomes))


__all__ = [
    "CommandRunner",
    "DirtyProbe",
    "RootProbe",
    "StepOutcome",
    "UpgradeReport",
    "checkout_root",
    "exec_argv",
    "execute_upgrade_steps",
    "run_command",
    "worktree_dirty",
]
