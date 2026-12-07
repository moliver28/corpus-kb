"""Offline tests for the research cycle (todo 20): schema pin, hard floor,
gate evaluators, resume points, and surface registration. NO database, NO
Ollama - the DB-bound E2E lives in test_cycle_fixture.py (r13 split).
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from corpus_kb.research import cycle as cycle_mod
from corpus_kb.research import cycle_events as ev
from corpus_kb.research import cycle_gates as gates
from corpus_kb.research import cycle_state as state
from corpus_kb.research import guide_copy
from corpus_kb.research.cycle_events import bounded_receipt, validate_cycle_event

# ---------------------------------------------------------------------------
# Pinned event schema
# ---------------------------------------------------------------------------


def test_event_names_and_required_fields_pinned() -> None:
    assert (
        frozenset(
            {
                "cycle_started",
                "stage_started",
                "stage_completed",
                "stage_unavailable",
                "gate_raised",
                "cycle_halted",
                "awaiting_approval",
                "approval_denied",
                "approval_reprompted",
                "cycle_completed",
            }
        )
        == ev.EVENT_NAMES
    )
    assert ev.EVENT_REQUIRED["cycle_halted"] == ("run_id", "gate", "exit_code", "action")
    assert ev.EVENT_REQUIRED["approval_reprompted"] == ("run_id", "stage")


def test_cycle_event_validates_known_and_unknown() -> None:
    ok = ev.cycle_event("stage_started", run_id="r", stage="ingest")
    assert ok["stage"] == "ingest"
    with pytest.raises(ValueError, match="unknown event name"):
        ev.cycle_event("nope", run_id="r")
    with pytest.raises(ValueError, match="missing field"):
        ev.cycle_event("stage_started", run_id="r")


def test_validate_cycle_event_reports_missing_fields() -> None:
    problems = validate_cycle_event({"event": "cycle_halted", "run_id": "r"})
    assert set(problems) == {
        "missing field: gate",
        "missing field: exit_code",
        "missing field: action",
    }


def test_recorder_accumulates_and_fails_loud() -> None:
    recorder = ev.CycleRecorder(json_output=False)
    recorder.emit("stage_started", run_id="r", stage="ingest")
    assert len(recorder.events) == 1
    with pytest.raises(ValueError):
        recorder.emit("stage_started", run_id="r")


def test_bounded_receipt_keeps_scalars_and_bounds_dicts() -> None:
    receipt: dict[str, Any] = {
        "status": "success",
        "run_id": "r1",
        "n_units": 5,
        "review": 2,
        "per_unit": {str(i): i for i in range(50)},
        "tags": ["a", "b"],
    }
    bounded = bounded_receipt(receipt)
    assert bounded["status"] == "success"
    assert isinstance(bounded["per_unit"], dict) and len(cast(dict, bounded["per_unit"])) <= 12
    assert bounded["tags"] == ["a", "b"]


# ---------------------------------------------------------------------------
# Hard floor + halt configuration
# ---------------------------------------------------------------------------


def test_hard_floor_survives_config_removal() -> None:
    assert frozenset({"codebook_promotion"}) == gates.HARD_FLOOR_GATES
    halt_set = gates.effective_halt_on(["drift_alarm"])
    assert "codebook_promotion" in halt_set
    assert "drift_alarm" in halt_set
    assert "codebook_promotion" in gates.effective_halt_on([])


def test_default_config_halt_on_matches_gate_module() -> None:
    from corpus_kb.config import get_default_config

    research_cfg = cast(dict, get_default_config()["research"])
    cycle_cfg = cast(dict, research_cfg["cycle"])
    assert list(cycle_cfg["halt_on"]) == list(gates.DEFAULT_HALT_ON)
    halt_set = gates.effective_halt_on(cycle_cfg["halt_on"])
    assert halt_set >= gates.ALL_GATES


def test_unknown_gate_name_rejected() -> None:
    with pytest.raises(gates.UnknownGateError, match="not_a_gate"):
        gates.effective_halt_on(["not_a_gate"])


def test_gate_exit_codes_distinct_and_pinned() -> None:
    codes = sorted(gates.GATE_EXIT_CODES.values())
    assert len(set(codes)) == len(codes)
    assert gates.GATE_EXIT_CODES["codebook_promotion"] == 10
    assert gates.GATE_EXIT_CODES["human_parity_breach"] == 16
    assert gates.EXIT_APPROVAL_DENIED == 20
    assert gates.EXIT_AWAITING_APPROVAL == 21
    assert gates.EXIT_UNAVAILABLE == 2


# ---------------------------------------------------------------------------
# Gate evaluators (pure)
# ---------------------------------------------------------------------------


def test_gate_from_inductive_fires_on_dbcv_drop() -> None:
    assert gates.gate_from_inductive({"dbcv_drop_flag": False}) == []
    assert gates.gate_from_inductive({}) == []
    findings = gates.gate_from_inductive({"dbcv_drop_flag": True, "dbcv_baseline": 0.5})
    assert [f.gate for f in findings] == ["drift_alarm"]


def test_gate_pending_proposals_is_the_floor_gate() -> None:
    assert gates.gate_pending_proposals(0, "run") is None
    finding = gates.gate_pending_proposals(3, "run-1")
    assert finding is not None and finding.gate == "codebook_promotion"
    assert finding.detail["pending_proposals"] == 3


def _code(code_id: str, theory: dict[str, object]) -> dict[str, object]:
    return {"code_id": code_id, "theory": theory}


def test_gate_from_theories_flags_unreliable_and_interpretive() -> None:
    codes = [
        _code("a", {"thresholds": {"threshold_unreliable": True}}),
        _code("b", {"thresholds": {"threshold_unreliable": False}, "is_interpretive": True}),
        _code("c", {"thresholds": {"threshold_unreliable": False}}),
    ]
    by_gate = {f.gate: f for f in gates.gate_from_theories(codes)}
    assert set(by_gate) == {"threshold_unreliable", "interpretive_code_review"}
    assert by_gate["threshold_unreliable"].detail["codes"] == ["a"]
    assert by_gate["interpretive_code_review"].detail["codes"] == ["b"]
    assert gates.gate_from_theories([_code("d", {})]) == []


def test_gate_from_deductive_maps_unresolved_and_conformal() -> None:
    assert gates.gate_from_deductive({"review": 0}, None, 0) == []
    # F-7 convergence: routed volume whose escalations were all accepted or
    # overridden no longer holds the cycle (the old gate fired on review>0,
    # making exit 0 unreachable on all-review corpora).
    assert gates.gate_from_deductive({"review": 63}, None, 0) == []
    # UNRESOLVED queue items fire the gate, even with a stale summary count.
    findings = gates.gate_from_deductive({"review": 0}, None, 2)
    assert [f.gate for f in findings] == ["gray_zone_escalation"]
    assert findings[0].detail["pending_reviews"] == 2
    assert "await a decision" in findings[0].reason
    findings = gates.gate_from_deductive({"review": 4}, None, 4)
    assert [f.gate for f in findings] == ["gray_zone_escalation"]
    checkpoint = {"conformal": {"nominal_coverage": 0.9, "empirical_coverage": 0.85}}
    findings = gates.gate_from_deductive({"review": 0}, checkpoint, 0)
    assert [f.gate for f in findings] == ["gray_zone_escalation"]
    assert "conformal" in findings[0].reason
    ok = gates.gate_from_deductive(
        {"review": 0}, {"conformal": {"nominal_coverage": 0.9, "empirical_coverage": 0.95}}, 0
    )
    assert ok == []


def test_gate_from_report_maps_overlap_and_parity() -> None:
    assert gates.gate_from_report({}) == []
    findings = gates.gate_from_report({"overlap": {"flagged_pairs": [{"a": 1}]}})
    assert [f.gate for f in findings] == ["overlap_conflict"]
    findings = gates.gate_from_report({"keywords": {"conflicts": [{"kw": "x"}]}})
    assert [f.gate for f in findings] == ["overlap_conflict"]
    findings = gates.gate_from_report({"g3_audit": {"halt_gate": "human_parity_breach"}})
    assert [f.gate for f in findings] == ["human_parity_breach"]
    findings = gates.gate_from_report({"g3_audit": {"parity_breach": True}})
    assert [f.gate for f in findings] == ["human_parity_breach"]
    findings = gates.gate_from_report({"g3_audit": {"parity_breach": False, "halt_gate": None}})
    assert findings == []


# ---------------------------------------------------------------------------
# Stage list + resume points
# ---------------------------------------------------------------------------


def test_stage_chain_pinned() -> None:
    assert cycle_mod.STAGES == (
        "ingest",
        "inductive",
        "deductive",
        "keywords",
        "report",
        "notebook",
    )


def test_stages_after_matches_resume_semantics() -> None:
    assert cycle_mod.stages_after(None) == cycle_mod.STAGES
    assert cycle_mod.stages_after("ingest") == cycle_mod.STAGES[1:]
    assert cycle_mod.stages_after("report") == ("notebook",)
    assert cycle_mod.stages_after("notebook") == ()
    assert cycle_mod.stages_after("bogus") == cycle_mod.STAGES


def test_resume_point_from_checkpoint_kinds() -> None:
    assert state.resume_point(None) == (None, None)
    assert state.resume_point({"checkpoint": {"kind": "stage_complete", "stage": "ingest"}}) == (
        "ingest",
        None,
    )
    assert state.resume_point(
        {"checkpoint": {"kind": "gate_halt", "gate": "codebook_promotion", "stage": "inductive"}}
    ) == ("inductive", "codebook_promotion")
    assert state.resume_point(
        {"checkpoint": {"kind": "approval_denied", "stage": "deductive"}}
    ) == ("deductive", None)
    assert state.resume_point({"checkpoint": {"kind": "cycle_complete"}}) == (None, None)
    assert state.resume_point({"checkpoint": {}}) == (None, None)


def test_resume_point_explicit_rerun_clears_a_denial() -> None:
    """Issue 306: an explicit re-run starts AT the denied stage (ask again)."""
    denied = {"checkpoint": {"kind": "approval_denied", "stage": "deductive"}}
    # Explicit (retry_denied): resume after the PREDECESSOR, so the chain
    # starts at the denied stage and its boundary asks again.
    assert state.resume_point(denied, retry_denied=True) == ("inductive", None)
    assert cycle_mod.stages_after("inductive")[0] == "deductive"
    # First stage denied: the predecessor is None, so the full chain re-runs.
    first = {"checkpoint": {"kind": "approval_denied", "stage": "ingest"}}
    assert state.resume_point(first, retry_denied=True) == (None, None)
    assert cycle_mod.stages_after(None)[0] == "ingest"
    # Last stage denied: resume after report, so notebook is the one stage.
    last = {"checkpoint": {"kind": "approval_denied", "stage": "notebook"}}
    assert state.resume_point(last, retry_denied=True) == ("report", None)
    # Implicit (default): the denial holds, the skip stays.
    assert state.resume_point(denied) == ("deductive", None)
    # Gate halts and completions never clear, whatever the flag says.
    halt = {"checkpoint": {"kind": "gate_halt", "gate": "codebook_promotion", "stage": "ingest"}}
    assert state.resume_point(halt, retry_denied=True) == ("ingest", "codebook_promotion")
    done = {"checkpoint": {"kind": "cycle_complete"}}
    assert state.resume_point(done, retry_denied=True) == (None, None)


def test_halted_gate_respects_halt_set_and_suppression() -> None:
    findings = [
        gates.GateFinding("drift_alarm", "r1"),
        gates.GateFinding("codebook_promotion", "r2"),
    ]
    halt = cycle_mod._halted_gate(findings, gates.ALL_GATES, None)
    assert halt is not None and halt.gate == "drift_alarm"
    halt = cycle_mod._halted_gate(findings, frozenset({"codebook_promotion"}), "codebook_promotion")
    assert halt is None
    halt = cycle_mod._halted_gate(findings, frozenset({"codebook_promotion"}), None)
    assert halt is not None and halt.gate == "codebook_promotion"


# ---------------------------------------------------------------------------
# Issue 306 (ruling 2a): explicit re-run clears a denial; the watch is
# implicit and never does.
# ---------------------------------------------------------------------------


def test_cycle_options_default_treats_a_run_as_explicit() -> None:
    """A direct run_cycle call is a human invocation: denials re-prompt."""
    assert cycle_mod.CycleOptions().retry_denied is True


async def test_watch_rearms_stay_implicit_and_never_clear_denials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The watch arms itself, so it forces retry_denied=False (issue 306)."""
    seen: dict[str, object] = {}

    async def fake_run_cycle(pool: Any, tenant: Any, **kwargs: Any) -> int:
        seen.update(kwargs)
        return 0

    async def one_pending(pool: Any, tenant: Any, directory: Any) -> int:
        return 1

    monkeypatch.setattr(cycle_mod, "run_cycle", fake_run_cycle)
    monkeypatch.setattr(state, "pending_files", one_pending)
    code = await state.watch_cycle(
        cast(Any, object()),
        cast(Any, "00000000-0000-0000-0000-000000000001"),
        "unused",
        max_arms=1,
        json_output=True,
    )
    assert code == 0
    assert seen.get("retry_denied") is False


# ---------------------------------------------------------------------------
# Taught gates (guide_copy) + surfaces
# ---------------------------------------------------------------------------


def test_guide_copy_has_taught_copy_for_every_gate() -> None:
    from corpus_kb.research.cycle_render import GATE_GUIDE

    assert set(GATE_GUIDE) == gates.ALL_GATES
    for gate, (taught, look, action) in GATE_GUIDE.items():
        assert taught and look and action, gate
        assert "AWAITING HUMAN" not in taught  # header is templated separately


def test_promotion_gate_taught_block_covers_consequences() -> None:
    assert "If you promote" in guide_copy.GATE_CODEBOOK_PROMOTION_PROMOTE_CONSEQUENCE
    assert "If you skip" in guide_copy.GATE_CODEBOOK_PROMOTION_SKIP_CONSEQUENCE
    assert "codebook promote" in guide_copy.GATE_CODEBOOK_PROMOTION_ACTION
    assert guide_copy.CYCLE_HALT_HEADER.format(gate="x") == "AWAITING HUMAN: x"


def test_cycle_constants_reference_real_docs() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    docs = {p.name for p in (root / "docs").rglob("*.md")}
    for name in (
        guide_copy.CYCLE_DOC,
        guide_copy.CYCLE_STAGE_INGEST_DOC,
        guide_copy.CYCLE_STAGE_INDUCTIVE_DOC,
        guide_copy.CYCLE_STAGE_DEDUCTIVE_DOC,
        guide_copy.CYCLE_STAGE_KEYWORDS_DOC,
        guide_copy.CYCLE_STAGE_REPORT_DOC,
        guide_copy.CYCLE_STAGE_NOTEBOOK_DOC,
    ):
        rel = Path(name.split("#")[0]).name
        assert rel in docs, name
    assert guide_copy.CYCLE_DOC.startswith("docs/research/README.md#")
    research_doc = (root / "docs" / "research" / "README.md").read_text(encoding="utf-8").lower()
    assert "research cycle" in research_doc


def test_cycle_surface_registered_and_tool_name_valid() -> None:
    from corpus_kb._setup import validate_configs
    from corpus_kb.registry import surfaces as reg

    surfaces = {s.name: s for s in reg.SURFACES}
    cycle_surface = surfaces["research-cycle"]
    assert cycle_surface.cli_path == "research cycle"
    assert cycle_surface.mcp_tool == "research_cycle"
    assert cycle_surface.mcp_tool in validate_configs.VALID_TOOL_NAMES
    wrappers = {w.name for w in reg.ACTIVE_WRAPPERS}
    assert "corpus-research-cycle" in wrappers


def test_cycle_cli_command_registered() -> None:
    from corpus_kb import cli

    names = [c.name for c in cli.research_app.registered_commands]
    assert "cycle" in names


def test_mcp_tool_status_mapping() -> None:
    from corpus_kb.research.cycle_gates import (
        EXIT_APPROVAL_DENIED,
        EXIT_AWAITING_APPROVAL,
        EXIT_UNAVAILABLE,
    )
    from corpus_kb.tools import cycle_tools

    assert cycle_tools._status_for(0, False) == "completed"
    assert cycle_tools._status_for(EXIT_AWAITING_APPROVAL, False) == "awaiting_approval"
    assert cycle_tools._status_for(EXIT_APPROVAL_DENIED, False) == "approval_denied"
    assert cycle_tools._status_for(EXIT_UNAVAILABLE, False) == "unavailable"
    assert cycle_tools._status_for(10, True) == "halted"
    assert cycle_tools._status_for(10, False) == "stopped"


def test_cycle_embedder_preflight_copy_names_the_fix() -> None:
    assert "embedding.provider" in guide_copy.CYCLE_NO_EMBEDDINGS
    assert "qwen3-embedding" in guide_copy.CYCLE_NO_EMBEDDINGS


def test_run_cycle_rejects_unknown_mode() -> None:
    import asyncio

    with pytest.raises(ValueError, match="unknown cycle mode"):
        asyncio.run(
            cycle_mod.run_cycle(
                cast(Any, object()),
                cast(Any, "00000000-0000-0000-0000-000000000001"),
                mode="sideways",
            )
        )


# ---------------------------------------------------------------------------
# F4: the proposal step can never crash a finished cycle (honest receipt)
# ---------------------------------------------------------------------------


class _PoisonedRepository:
    def get(self, _aggregate_id: Any) -> Any:
        raise RuntimeError("poisoned aggregate: projection drift")


class _PoisonedApp:
    repository = _PoisonedRepository()


class _PoisonedHandler:
    app = _PoisonedApp()


def _monitor_alarms() -> list[Any]:
    from corpus_kb.research.monitoring import Alarm

    return [Alarm("drift_alarm", "drift", "dbcv dropped", {"a": 1})]


async def test_propose_alarms_poisoned_aggregate_lands_as_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import UUID as _UUID

    from corpus_kb.research.release_read import ActiveRelease as ReadRelease

    async def released(_pool: Any, _tenant: Any, _version: Any) -> ReadRelease:
        return ReadRelease(
            release_id="r-1",
            state="released",
            manifest_sha256="a" * 64,
            codebook_version_sha256="b" * 64,
            released_at=None,
            profile="team-codebook",
        )

    monkeypatch.setattr("corpus_kb.research.deduction_guard.resolve_active_release", released)
    receipt = await cycle_mod._propose_alarms(
        cast(Any, object()),
        _PoisonedHandler(),
        _UUID("00000000-0000-0000-0000-000000000001"),
        _UUID("00000000-0000-0000-0000-000000000002"),
        _monitor_alarms(),
        json_output=True,
    )
    assert receipt is not None
    assert receipt["status"] == "proposal_failed"
    assert "RuntimeError" in str(receipt["reason"])
    assert receipt["alarms"]  # the alarms are kept, not dropped


async def test_propose_alarms_release_read_failure_lands_as_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import UUID as _UUID

    async def boom(_pool: Any, _tenant: Any, _version: Any) -> Any:
        raise KeyError("codebook_releases row vanished mid-cycle")

    monkeypatch.setattr("corpus_kb.research.deduction_guard.resolve_active_release", boom)
    receipt = await cycle_mod._propose_alarms(
        cast(Any, object()),
        _PoisonedHandler(),
        _UUID("00000000-0000-0000-0000-000000000001"),
        _UUID("00000000-0000-0000-0000-000000000002"),
        _monitor_alarms(),
        json_output=True,
    )
    assert receipt is not None
    assert receipt["status"] == "proposal_failed"
    assert "KeyError" in str(receipt["reason"])


async def test_propose_alarms_still_honest_without_alarms_or_version() -> None:
    from uuid import UUID as _UUID

    quiet = await cycle_mod._propose_alarms(
        cast(Any, object()),
        _PoisonedHandler(),
        _UUID("00000000-0000-0000-0000-000000000001"),
        None,
        [],
        json_output=True,
    )
    assert quiet is None


# ---------------------------------------------------------------------------
# F8: the deductive stage receives the injected config (no disk reload)
# ---------------------------------------------------------------------------


async def test_stage_deductive_threads_cfg_and_allow_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.research import cycle_reads, cycle_stages, deductive_run

    seen: dict[str, object] = {}

    async def fake_run_deductive(_pool: Any, _tenant: Any, _version: Any, **kwargs: Any) -> dict:
        seen.update(kwargs)
        return {"status": "success"}

    monkeypatch.setattr(deductive_run, "run_deductive", fake_run_deductive)

    async def no_latest(_pool: Any, _tenant: Any) -> Any:
        return "version-1"

    monkeypatch.setattr(cycle_reads, "latest_version_id", no_latest)

    async def no_catch_up(*_args: Any) -> None:
        return None

    monkeypatch.setattr(cycle_stages, "_catch_up_all", no_catch_up)

    cfg = {"research": {"release": {"enforcement": "enforce"}}}
    summary = await cycle_stages.stage_deductive(
        cast(Any, object()),
        cast(Any, (object(), object(), object(), object(), object(), object())),
        cast(Any, "00000000-0000-0000-0000-000000000001"),
        None,
        None,
        cfg=cfg,
        allow_draft=True,
    )
    assert summary == {"status": "success"}
    assert seen["cfg"] == cfg
    assert seen["allow_draft"] is True


def test_unreleased_draft_halt_is_wired_into_the_default_posture() -> None:
    from corpus_kb.config import get_default_config

    configured = cast(Any, get_default_config()["research"]["cycle"]["halt_on"])
    halt_on = gates.effective_halt_on(configured)
    assert gates.GATE_UNRELEASED_DRAFT in halt_on
    assert gates.GATE_EXIT_CODES[gates.GATE_UNRELEASED_DRAFT] == 17


# ---------------------------------------------------------------------------
# Exit-code surfacing: help epilog + the catalogue row in the inventory
# ---------------------------------------------------------------------------


def test_inventory_row_carries_the_cycle_exit_codes() -> None:
    """The research_cycle catalogue row publishes the documented exit codes.

    The op is a full catalogue row since the surface-parity wave (the
    offline parity gate stubs the pipeline), and the harness must be able
    to read its exit contract from the inventory. The tuple must agree
    with cycle_gates — the ONE exit-code table — plus the universal 0.
    """
    from corpus_kb.cli.cli_operations import build_inventory
    from corpus_kb.contracts import get_operation

    row = get_operation("research_cycle")
    assert row is not None and row.exit_codes is not None

    expected = (
        0,
        gates.EXIT_UNAVAILABLE,
        *sorted(gates.GATE_EXIT_CODES.values()),
        gates.EXIT_APPROVAL_DENIED,
        gates.EXIT_AWAITING_APPROVAL,
    )
    assert tuple(sorted(row.exit_codes)) == tuple(sorted(expected))

    ops_json = {r["name"]: r for r in build_inventory()["operations"]}
    assert ops_json["research_cycle"]["exit_codes"] == list(row.exit_codes)
