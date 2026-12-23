"""Every registered CLI command renders ``--help`` and exits clean.

The CLI is the largest surface (the registry in
``src/corpus_kb/registry/surfaces.py``). Per-command behavior is held by
handler tests and the surface parity gate, but nothing pinned that every
command reachable from ``corpus-kb`` is actually wired: a register call
that forgets a group, or a callback whose import breaks, would only show
up when a user types it. This smoke walks the live Typer tree and invokes
``--help`` on every leaf, so each command must resolve and render.
"""

from __future__ import annotations

import typer
from typer.testing import CliRunner

from corpus_kb.cli import app


def _command_paths(node: typer.Typer, prefix: list[str] | None = None) -> list[list[str]]:
    """Every command path under ``node``, depth first, groups included."""
    prefix = prefix or []
    paths: list[list[str]] = []
    for command in node.registered_commands:
        name = command.name or ""
        if not name and command.callback is not None:
            name = command.callback.__name__.replace("_", "-")
        paths.append([*prefix, name])
    for group in node.registered_groups:
        if group.typer_instance is None:
            continue
        group_path = [*prefix, group.name or ""]
        paths.append(group_path)
        paths.extend(_command_paths(group.typer_instance, group_path))
    return paths


COMMAND_PATHS = _command_paths(app)


def test_the_tree_is_not_empty() -> None:
    """Guard the walk itself: a broken collector would make the smoke vacuous."""
    assert len(COMMAND_PATHS) > 50


def test_every_command_help_renders() -> None:
    """One ``--help`` invocation per command path; all must exit 0."""
    runner = CliRunner()
    failures: list[str] = []
    for path in COMMAND_PATHS:
        result = runner.invoke(app, [*path, "--help"])
        if result.exit_code != 0:
            failures.append(f"{' '.join(path)} -> {result.exit_code}: {result.output[-300:]}")
    assert not failures, "\n".join(failures)
