"""Plugin rows in the analysis method register (issue #449).

A third-party package contributes one row through the
``corpus_kb.method_register`` entry-point group. The row keeps the repo
ledger 01-33 intact, joins the derived dataflow ladder, the journey
gating view, the route ``next_methods`` chain, the UI manifest, and the
generated docs table.
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from typing import Any

import pytest

from corpus_kb._setup.doctor_journey_maps import journey_prerequisites
from corpus_kb._setup.gen_ui_manifest_methods import build_method_entries
from corpus_kb.analysis.method_register import MethodRecord, MethodRegister
from corpus_kb.analysis.method_register_dataflow import (
    derive_edges,
    ladder_next,
    ladder_prerequisites,
)
from corpus_kb.analysis.method_register_loader import load_method_register
from corpus_kb.errors import ValidationError
from corpus_kb.tools.analysis_route_next import next_methods_for

REPO = Path(__file__).resolve().parent.parent
PLUGIN_ID = "acme:01"
PLUGIN_GROUP = "corpus_kb.method_register"


class _FakeEntry:
    """One entry point double: ``load`` returns the configured payload."""

    def __init__(self, name: str, payload: object) -> None:
        self.name = name
        self._payload = payload

    def load(self) -> object:
        return self._payload


def _plugin_row(**overrides: Any) -> dict[str, Any]:
    """One valid plugin row with a produces/consumes declaration."""
    row: dict[str, Any] = {
        "id": PLUGIN_ID,
        "name": "Plugin prediction builder",
        "summary": "A short active summary for the plugin row.",
        "paradigm": "supervised",
        "evidence_label": "model_based",
        "inputs_required": ["raw_text", "labels"],
        "calibration_effort": "low",
        "autonomy": "automated_with_audit",
        "complexity_tier": "baseline",
        "selection_priority": "first",
        "selection_notes": "First for the plugin test need.",
        "robustness_caveat": "Results change with the input wording.",
        "bias_risk": "The method can favor common wording.",
        "efficiency_workload": "One pass over n records.",
        "output_family": "labels",
        "output_shape": "Predicted labels per record.",
        "usage_guidance": "Use it for plugin test screening.",
        "validation_required": "Inspect a sample before use.",
        "permitted_claims": "Exploratory plugin claims.",
        "do_not_claim": "Do not claim validated labels.",
        "implementation_status": "implemented_new",
        "op": "classification_build",
        "sources": ["https://example.org/plugin-source"],
        "difficulty": "novice",
        "concepts": ["classification"],
        "produces": ["predictions"],
        "consumes": ["labels"],
        "question_phrases": [
            "Which plugin method builds predictions from my labels?",
            "How do I run the plugin prediction builder on this corpus?",
            "Can a plugin method classify records with my existing labels?",
            "I need the plugin prediction workflow for labeled text.",
            "Show the plugin method that consumes labels and builds predictions.",
        ],
    }
    row.update(overrides)
    return row


def _install_plugins(monkeypatch: pytest.MonkeyPatch, entries: list[_FakeEntry]) -> None:
    """Patch entry-point discovery and reset the per-process plugin cache."""
    from corpus_kb.analysis import method_register_plugins

    method_register_plugins.reset_plugin_cache()

    def fake_entry_points(*, group: str) -> list[_FakeEntry]:
        assert group == PLUGIN_GROUP
        return entries

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


@pytest.fixture()
def clean_plugin_cache() -> Any:
    """Reset the plugin discovery cache before and after each test."""
    from corpus_kb.analysis import method_register_plugins

    method_register_plugins.reset_plugin_cache()
    yield
    method_register_plugins.reset_plugin_cache()


def test_plugin_id_shape_accepts_namespaced_and_rejects_bare_numbers() -> None:
    row = _plugin_row()
    register = MethodRegister.model_validate(
        {
            "register_version": "1.0.0",
            "source_document": {"title": "t", "path_note": "p"},
            "selection_rules": ["rule"],
            "adjacent_candidates": "note",
            "methods": [row],
        }
    )
    assert register.methods[0].id == PLUGIN_ID
    for bad in ("acme:1", "ACME:01", "acme:00", "34"):
        with pytest.raises(ValueError):
            MethodRecord.model_validate({**row, "id": bad})


def test_plugin_row_joins_ledger_ladder_journey_route_manifest_and_docs(
    clean_plugin_cache: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_plugins(monkeypatch, [_FakeEntry("acme", _plugin_row())])
    register = load_method_register({})
    methods = register.methods
    by_id = {row.id: row for row in methods}

    assert len(methods) == 34
    assert PLUGIN_ID in by_id
    assert sorted(row.id for row in methods if ":" not in row.id) == [
        f"{index:02d}" for index in range(1, 34)
    ]

    assert ladder_prerequisites(methods, PLUGIN_ID) == ["04", "33"]
    assert PLUGIN_ID in ladder_next(methods, "04")
    assert ladder_next(methods, PLUGIN_ID) == ["20"]
    edges = derive_edges(methods)
    assert (PLUGIN_ID, "20") in edges
    assert ("04", PLUGIN_ID) in edges

    assert PLUGIN_ID in journey_prerequisites(register, "20")
    from corpus_kb.contracts import OPERATIONS

    items = next_methods_for(register, by_id["04"])
    assert items[0]["method_id"] == PLUGIN_ID
    assert items[0]["run"] == "corpus-kb classification-build"
    assert by_id[PLUGIN_ID].op in {operation.name for operation in OPERATIONS}

    entries = {str(entry["id"]): entry for entry in build_method_entries(REPO)}
    assert PLUGIN_ID in entries
    assert entries[PLUGIN_ID]["prerequisites"] == ["04", "33"]
    assert entries[PLUGIN_ID]["next"] == ["20"]

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_method_register_docs_plugin_test", REPO / "scripts" / "gen_method_register_docs.py"
    )
    assert spec is not None and spec.loader is not None
    gen: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    payload = gen.load_register(REPO)
    assert PLUGIN_ID in {str(method["id"]) for method in payload["methods"]}
    prereqs, nexts, _ = gen.ladder_views(REPO)
    assert prereqs[PLUGIN_ID] == ["04", "33"]
    assert nexts[PLUGIN_ID] == ["20"]


def test_plugin_id_cannot_take_a_repo_id(
    clean_plugin_cache: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_plugins(monkeypatch, [_FakeEntry("acme", _plugin_row(id="01"))])
    with pytest.raises(ValidationError, match="reserved"):
        load_method_register({})


def test_plugin_after_target_must_exist_in_merged_graph(
    clean_plugin_cache: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_plugins(monkeypatch, [_FakeEntry("acme", _plugin_row(after=["acme:99"]))])
    with pytest.raises(ValidationError, match="acme:99"):
        load_method_register({})


def test_plugin_cycle_with_repo_row_is_rejected(
    clean_plugin_cache: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycle_row = _plugin_row(produces=["labels"], consumes=["labels"])
    _install_plugins(monkeypatch, [_FakeEntry("acme", cycle_row)])
    with pytest.raises(ValidationError, match="cycle"):
        load_method_register({})
