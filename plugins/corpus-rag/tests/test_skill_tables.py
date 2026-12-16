"""Skill table checks (uxr registry spine, plan Tasks 1 and 3).

Task 1: corpus-analyze shows the route-then-run flow. It names
``analysis-route`` and ``run_hint``, and it no longer ends in a dead
"offer to run the method" line.

Task 3: corpus-uxr carries a method support pass that names the four
registry ops and states that method output advises while the
researcher decides.

The corpus-guide front-door pins live here too: the skill names the
``corpus-rag guide`` command, asks on ``ambiguous``, and states the
``insufficient`` next step.

The gate for the corpus-research op table lives engine-side in
``tests/test_plugin_skill_table_gate.py``.

Stdlib only.
"""

from __future__ import annotations

from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]

ANALYZE_SKILL = (PLUGIN / "skills/corpus-analyze/SKILL.md").read_text(encoding="utf-8")
ANALYZE_COMMAND = (PLUGIN / "commands/corpus-analyze.md").read_text(encoding="utf-8")
UXR_SKILL = (PLUGIN / "skills/corpus-uxr/SKILL.md").read_text(encoding="utf-8")
GUIDE_SKILL = (PLUGIN / "skills/corpus-guide/SKILL.md").read_text(encoding="utf-8")
GUIDE_COMMAND = (PLUGIN / "commands/corpus-guide.md").read_text(encoding="utf-8")


def test_analyze_skill_names_the_router() -> None:
    assert "analysis_route" in ANALYZE_SKILL


def test_analyze_skill_presents_run_hint_rows() -> None:
    assert "run_hint" in ANALYZE_SKILL
    for key in ("method_id", "name", "why"):
        assert key in ANALYZE_SKILL


def test_analyze_skill_has_no_dead_end_offer() -> None:
    assert "offer to run the method" not in ANALYZE_SKILL.lower()


def test_analyze_skill_renders_degraded_mode() -> None:
    assert "degraded" in ANALYZE_SKILL.lower()


def test_analyze_command_follows_the_router() -> None:
    assert "analysis_route" in ANALYZE_COMMAND


def test_uxr_skill_names_the_four_method_ops() -> None:
    for op in (
        "keyphrases_extract",
        "clusters_inspect",
        "sentiment_screen",
        "contradictions_screen",
    ):
        assert op in UXR_SKILL, op


def test_uxr_skill_states_method_output_advises() -> None:
    assert "advises" in UXR_SKILL.lower()


def test_guide_skill_names_the_guide_command() -> None:
    assert 'corpus-rag guide "<goal>"' in GUIDE_SKILL


def test_guide_skill_asks_on_ambiguous() -> None:
    assert "ambiguous" in GUIDE_SKILL
    assert "ask the user" in GUIDE_SKILL


def test_guide_skill_states_the_insufficient_next_step() -> None:
    assert "insufficient" in GUIDE_SKILL
    assert "corpus-kb operations" in GUIDE_SKILL


def test_guide_skill_points_at_the_next_step_line() -> None:
    assert "Next step" in GUIDE_SKILL


def test_guide_command_follows_the_skill() -> None:
    assert "corpus-guide" in GUIDE_COMMAND
    assert "corpus-rag guide" in GUIDE_COMMAND
    assert "ambiguous" in GUIDE_COMMAND
    assert "insufficient" in GUIDE_COMMAND
