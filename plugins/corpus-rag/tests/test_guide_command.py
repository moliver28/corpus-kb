"""Guide command pins: the novice front door output shapes.

``cmd_guide`` runs the engine CLI through one subprocess seam. The seam
and the CLI resolver are faked here; no test starts an engine or a
server. The pins hold the exact lines a novice sees: engine-down,
resolved, ambiguous, insufficient, malformed output, and the parser
wiring.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

import cli_spec  # noqa: E402
import guide_command  # noqa: E402

GOAL = "find duplicate transcripts"

RESOLVED = {
    "status": "resolved",
    "goal": GOAL,
    "matches": [
        {
            "name": "duplicates_screen",
            "cli": "corpus-rag op duplicates_screen -p <slug>",
            "why": ["finds near-duplicate documents", "safe on a new study"],
            "score": 0.9,
        },
        {
            "name": "search",
            "cli": 'corpus-rag search "<topic words>" -p <slug>',
            "why": "lists hits for topic words",
            "score": 0.4,
        },
    ],
    "next_step": "Run the top command with your study slug.",
}


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    return tmp_path


def _fake_run(envelope: dict | None = None, *, returncode: int = 0, stdout: str = ""):
    def fake_run(command, **kw):
        assert command[:2] == ["corpus-kb", "guide"]
        assert command[-1] == "--json"
        out = stdout if stdout != "" or envelope is None else json.dumps(envelope)
        return subprocess.CompletedProcess(command, returncode, out, "")

    return fake_run


def _args(goal: str = GOAL, k: int = 5) -> SimpleNamespace:
    return SimpleNamespace(goal=goal, k=k)


def test_engine_down_prints_the_status_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No engine CLI anywhere: one honest line and a nonzero exit."""
    monkeypatch.setattr(guide_command, "engine_cli", lambda: None)
    code = guide_command.cmd_guide(_args())
    assert code == 1
    assert capsys.readouterr().out == "Engine down. Run `corpus-rag status`.\n"


def test_engine_spawn_failure_prints_the_status_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI path exists but will not start: the same honest line."""
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")

    def boom(command, **kw):
        raise FileNotFoundError(command)

    monkeypatch.setattr(guide_command.subprocess, "run", boom)
    assert guide_command.cmd_guide(_args()) == 1
    assert "Engine down. Run `corpus-rag status`." in capsys.readouterr().out


def test_resolved_prints_top_match_then_others(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")
    monkeypatch.setattr(guide_command.subprocess, "run", _fake_run(RESOLVED))
    assert guide_command.cmd_guide(_args()) == 0
    out = capsys.readouterr().out
    assert "Goal: find duplicate transcripts\n" in out
    assert "Top match: duplicates_screen (score 0.9)\n" in out
    assert "  Why: finds near-duplicate documents; safe on a new study\n" in out
    assert "  Run: corpus-rag op duplicates_screen -p <slug>\n" in out
    assert "Other matches:\n" in out
    assert "  search (score 0.4) - lists hits for topic words\n" in out
    assert "Next step: Run the top command with your study slug.\n" in out


def test_printing_is_deterministic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")
    monkeypatch.setattr(guide_command.subprocess, "run", _fake_run(RESOLVED))
    guide_command.cmd_guide(_args())
    first = capsys.readouterr().out
    guide_command.cmd_guide(_args())
    assert capsys.readouterr().out == first


def test_ambiguous_prints_the_ask_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")
    envelope = {
        "status": "ambiguous",
        "goal": GOAL,
        "matches": [
            {"name": "search", "cli": "corpus-rag search", "why": "broad", "score": 0.6},
            {"name": "ask", "cli": "corpus-rag ask", "why": "narrow", "score": 0.6},
        ],
        "next_step": "Ask which goal fits better.",
    }
    monkeypatch.setattr(guide_command.subprocess, "run", _fake_run(envelope))
    assert guide_command.cmd_guide(_args()) == 0
    out = capsys.readouterr().out
    assert "More than one command fits. Pick the one that matches your goal.\n" in out
    assert "Next step: Ask which goal fits better.\n" in out


def test_insufficient_prints_the_fallback_next_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")
    envelope = {"status": "insufficient", "goal": GOAL, "matches": []}
    monkeypatch.setattr(guide_command.subprocess, "run", _fake_run(envelope))
    assert guide_command.cmd_guide(_args()) == 0
    out = capsys.readouterr().out
    assert "No command fits this goal yet.\n" in out
    assert (
        "Next step: reword the goal, or run `corpus-kb operations` for the full list.\n" in out
    )


def test_malformed_output_is_honest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")
    monkeypatch.setattr(
        guide_command.subprocess, "run", _fake_run(stdout="plain text, not JSON")
    )
    assert guide_command.cmd_guide(_args()) == 2
    assert "not ok: corpus-kb guide printed a non-JSON document." in capsys.readouterr().out


def test_engine_failure_detail_is_passed_through(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(guide_command, "engine_cli", lambda: "corpus-kb")

    def fail(command, **kw):
        result = subprocess.CompletedProcess(command, 1, "", "unknown command guide")
        return result

    monkeypatch.setattr(guide_command.subprocess, "run", fail)
    assert guide_command.cmd_guide(_args()) == 2
    assert "not ok: corpus-kb guide failed: unknown command guide" in capsys.readouterr().out


def test_parser_wiring() -> None:
    ns = cli_spec.parse_argv(["guide", GOAL, "-k", "3"])
    assert ns.command == "guide"
    assert ns.goal == GOAL
    assert ns.k == 3
    default = cli_spec.parse_argv(["guide", GOAL])
    assert default.k == 5
    assert cli_spec.HANDLERS["guide"] is guide_command.cmd_guide
