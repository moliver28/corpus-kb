"""Unit tests for the UX contract lock gate (scripts/ux_lock.py).

The gate compares one snapshot set over every user-visible surface with
the live surfaces. These tests pin the comparison mechanics: a clean set
passes, a scratch surface change fails with a visible diff, and --write
blesses the new snapshots. The committed set itself is enforced in CI by
``poe ux-lock``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from scripts import ux_lock, ux_lock_surfaces

SNAPSHOT_NAMES = (
    "cli_help.txt",
    "config.json",
    "http.json",
    "mcp.json",
    "socket.json",
    "ui.json",
)


def test_committed_snapshot_set_is_complete_and_parseable() -> None:
    """All six surface snapshots exist and JSON ones parse; CLI has no ANSI."""
    directory = ux_lock.SNAPSHOT_DIR
    names = {path.name for path in directory.iterdir() if path.is_file()}
    assert names == set(SNAPSHOT_NAMES)
    for name in SNAPSHOT_NAMES:
        text = (directory / name).read_text(encoding="utf-8")
        if name.endswith(".json"):
            assert isinstance(json.loads(text), dict), name
    cli_help = (directory / "cli_help.txt").read_text(encoding="utf-8")
    assert "=== corpus-kb ===" in cli_help
    assert "Usage: corpus-kb" in cli_help
    assert "\x1b[" not in cli_help
    ui = json.loads((directory / "ui.json").read_text(encoding="utf-8"))
    assert ui["schema"] == "ux-lock.ui.v1"
    assert len(ui["stages"]) == 8
    assert isinstance(ui["strings"], dict)


def test_command_paths_walk_every_nested_command() -> None:
    """The CLI help walk visits root, groups, and nested subcommands."""
    group = click.Group(
        "root",
        commands={
            "alpha": click.Group("alpha", commands={"beta": click.Command("beta")}),
            "gamma": click.Command("gamma"),
        },
    )
    assert ux_lock_surfaces.command_paths(group) == [
        (),
        ("alpha",),
        ("alpha", "beta"),
        ("gamma",),
    ]


def test_clean_snapshots_pass(tmp_path: Path) -> None:
    (tmp_path / "cli_help.txt").write_text("same\n", encoding="utf-8")
    assert ux_lock.compare_snapshots({"cli_help.txt": "same\n"}, tmp_path) == []


def test_scratch_surface_change_fails_with_diff(tmp_path: Path) -> None:
    """An unblessed change shows up red with the committed/live diff."""
    (tmp_path / "cli_help.txt").write_text("old help\n", encoding="utf-8")
    reports = ux_lock.compare_snapshots({"cli_help.txt": "new help\n"}, tmp_path)
    assert len(reports) == 1
    assert "cli_help.txt: snapshot drift" in reports[0]
    assert "-old help" in reports[0]
    assert "+new help" in reports[0]


def test_missing_snapshot_names_the_bless_command(tmp_path: Path) -> None:
    reports = ux_lock.compare_snapshots({"http.json": "{}\n"}, tmp_path)
    assert len(reports) == 1
    assert "missing snapshot" in reports[0]
    assert "--write" in reports[0]


def test_gate_exits_red_on_scratch_change(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(ux_lock, "SNAPSHOT_DIR", tmp_path)
    (tmp_path / "cli_help.txt").write_text("old help\n", encoding="utf-8")
    monkeypatch.setattr(ux_lock, "build_snapshots", lambda: {"cli_help.txt": "new help\n"})
    monkeypatch.setattr(ux_lock, "run_ui_snapshot", lambda write: None)
    assert ux_lock.main([]) == 1
    err = capsys.readouterr().err
    assert "ux-lock: FAILED" in err
    assert "snapshot drift" in err


def test_write_mode_blesses_the_new_snapshots(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setattr(ux_lock, "SNAPSHOT_DIR", tmp_path)
    monkeypatch.setattr(ux_lock, "build_snapshots", lambda: {"http.json": "{}\n"})

    def fake_ui(write: bool) -> str | None:
        assert write is True
        (tmp_path / "ui.json").write_text('{"schema": "ux-lock.ui.v1"}\n', encoding="utf-8")
        return None

    monkeypatch.setattr(ux_lock, "run_ui_snapshot", fake_ui)
    assert ux_lock.main(["--write"]) == 0
    assert (tmp_path / "http.json").read_text(encoding="utf-8") == "{}\n"
    assert (tmp_path / "ui.json").exists()
    assert "ux-lock: wrote 2 snapshots" in capsys.readouterr().out
