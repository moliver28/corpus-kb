"""Statements tau_dup gold-pair study pins (issue #636 / AM-10).

The labels, the measured cosines, and the sweep table are committed
artifacts. These tests keep the pinned operating point, the config leaf,
and the handler reader in lockstep without an Ollama call.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from corpus_kb.config import get_default_config
from corpus_kb.statements.tau_dup_study import (
    STATEMENTS_TAU_DUP_DEFAULT,
    LabeledPair,
    score_at,
    sweep,
    sweep_taus,
)
from corpus_kb.statements.templates import load_templates

REPO = Path(__file__).resolve().parents[1]
PAIRS_PATH = REPO / "tests" / "fixtures" / "statements" / "tau_dup_gold_pairs.jsonl"
RESULTS_PATH = REPO / "tests" / "fixtures" / "statements" / "tau_dup_gold_cosines.json"
STUDY_DOC = REPO / "docs" / "research" / "statements-tau-dup-study.md"
TEMPLATES_DIR = REPO / "config" / "claim_templates"
EXPECTED_TEMPLATES = {
    "preference",
    "opinion",
    "sentiment_target",
    "fact_triple",
    "numeric_claim",
    "temporal_change",
    "attribution",
    "statement",
}


def _pairs() -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in PAIRS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert rows, "gold-pair fixture must not be empty"
    return rows


def _results() -> dict[str, Any]:
    data = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_fixture_is_balanced_and_spread_across_templates() -> None:
    rows = _pairs()
    assert 100 <= len(rows) <= 200
    labels = [str(row["label"]) for row in rows]
    assert set(labels) == {"duplicate", "not_duplicate"}
    assert labels.count("duplicate") == labels.count("not_duplicate")
    ids = [str(row["pair_id"]) for row in rows]
    assert len(ids) == len(set(ids))
    by_template: dict[str, int] = {}
    for row in rows:
        by_template[str(row["template_id"])] = by_template.get(str(row["template_id"]), 0) + 1
    assert set(by_template) == EXPECTED_TEMPLATES
    assert min(by_template.values()) >= 12
    for row in rows:
        assert str(row["rationale"]).strip()


def test_every_pair_matches_its_declared_template() -> None:
    catalogue = load_templates(TEMPLATES_DIR)
    for row in _pairs():
        expected = str(row["template_id"])
        assert catalogue.classify(str(row["text_a"])) == expected, row["pair_id"]
        assert catalogue.classify(str(row["text_b"])) == expected, row["pair_id"]


def test_results_cover_fixture_with_the_shipped_embedder() -> None:
    results = _results()
    digest = hashlib.sha256(PAIRS_PATH.read_bytes()).hexdigest()
    assert results["fixture_sha256"] == digest
    embedder = results["embedder"]
    assert embedder["model"] == "qwen3-embedding:4b"
    assert embedder["dimensions"] == 2560
    cosines = results["cosines"]
    assert set(cosines) == {str(row["pair_id"]) for row in _pairs()}
    assert all(-1.0 <= float(value) <= 1.0 for value in cosines.values())


def test_sweep_recomputes_and_pins_the_operating_point() -> None:
    results = _results()
    pairs = [
        LabeledPair(
            pair_id=str(row["pair_id"]),
            label=str(row["label"]),
            cosine=float(results["cosines"][str(row["pair_id"])]),
        )
        for row in _pairs()
    ]
    rows = sweep(pairs, sweep_taus())
    assert [row.tau for row in rows] == [0.70, 0.75, 0.80, 0.85, 0.90, 0.95]
    assert all(0.0 <= row.f1 <= 1.0 for row in rows)
    assert results["chosen_tau"] == STATEMENTS_TAU_DUP_DEFAULT == 0.91
    chosen = score_at(pairs, STATEMENTS_TAU_DUP_DEFAULT)
    assert round(chosen.precision, 4) == 0.92
    assert round(chosen.recall, 4) == 0.9583
    assert round(chosen.f1, 4) == 0.9388
    baseline = score_at(pairs, 0.85)
    assert chosen.f1 > baseline.f1 + 0.05
    fine = sweep(pairs, [round(0.70 + 0.01 * step, 2) for step in range(26)])
    best = max(fine, key=lambda row: (row.f1, row.tau))
    assert best.tau == STATEMENTS_TAU_DUP_DEFAULT


def test_config_leaf_matches_the_pinned_operating_point() -> None:
    defaults = get_default_config()
    statements = defaults["statements"]
    assert isinstance(statements, dict)
    assert statements["tau_dup"] == STATEMENTS_TAU_DUP_DEFAULT
    packaged = yaml.safe_load(
        (REPO / "src" / "corpus_kb" / "config.yaml").read_text(encoding="utf-8")
    )
    assert packaged["statements"]["tau_dup"] == STATEMENTS_TAU_DUP_DEFAULT
    inductive = defaults["research"]["inductive"]
    assert isinstance(inductive, dict)
    assert inductive["tau_dup"] == 0.85


def test_reader_prefers_the_statements_knob() -> None:
    from corpus_kb.tools.statements_tools import _tau_dup

    assert _tau_dup({}) == STATEMENTS_TAU_DUP_DEFAULT
    assert _tau_dup({"statements": {"tau_dup": 0.88}}) == 0.88
    assert _tau_dup({"research": {"inductive": {"tau_dup": 0.85}}}) == STATEMENTS_TAU_DUP_DEFAULT
    assert _tau_dup({"statements": {"tau_dup": 0.0}}) == STATEMENTS_TAU_DUP_DEFAULT
    assert _tau_dup({"statements": {"tau_dup": "junk"}}) == STATEMENTS_TAU_DUP_DEFAULT


def test_statement_tau_dup_validator_accepts_a_probability() -> None:
    from corpus_kb._setup.validate_configs_blocks import validate_statements_block

    base: dict[str, Any] = {
        "statements": {"enabled": True, "templates_dir": "config/claim_templates"}
    }
    assert (
        validate_statements_block({**base, "statements": {**base["statements"], "tau_dup": 0.91}})
        == []
    )
    for bad in (0, 1, -0.1, 1.2, True, "0.9"):
        errors = validate_statements_block(
            {**base, "statements": {**base["statements"], "tau_dup": bad}}
        )
        assert any("statements.tau_dup" in error for error in errors), bad


@pytest.mark.parametrize("tau", sweep_taus())
def test_study_doc_records_every_sweep_row(tau: float) -> None:
    text = STUDY_DOC.read_text(encoding="utf-8")
    assert f"| {tau:.2f} |" in text
    lowered = text.lower()
    assert "precision" in lowered and "recall" in lowered
    assert "0.91" in text
    assert "144" in text
