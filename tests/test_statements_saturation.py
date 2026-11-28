"""Claim-saturation tests: estimators, verdict bands, determinism.

The fixture vectors are sha256 one-hot over 1024 dims (the house
deterministic-vector pattern): identical texts answer cosine 1.0,
different texts 0.0. No model call anywhere.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from corpus_kb.statements import saturation_math as sm
from corpus_kb.statements.saturation import build_saturation

DIM = 1024
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _vec(text: str) -> list[float]:
    index = int(hashlib.sha256(text.encode()).hexdigest(), 16) % DIM
    vector = [0.0] * DIM
    vector[index] = 1.0
    return vector


def _row(
    index: int,
    text: str,
    document: str,
    *,
    template_id: str = "preference",
    project_id: str | None = None,
) -> dict[str, Any]:
    return {
        "statement_id": f"s-{index:04d}",
        "document_id": document,
        "text": text,
        "template_id": template_id,
        "observed_at": BASE + timedelta(minutes=index),
        "project_id": project_id,
    }


def _world(documents: int, types: list[str], introduce_first: int = 5) -> list[dict[str, Any]]:
    """Documents 1..documents; the first `introduce_first` docs add one
    new claim type each; every later doc repeats an existing type. A
    type's rows share IDENTICAL text, so they land in one cluster."""
    rows: list[dict[str, Any]] = []
    index = 0
    for doc in range(1, documents + 1):
        kinds = types[:doc] if doc <= introduce_first else [types[doc % len(types)]]
        for kind in kinds:
            rows.append(_row(index, f"claim {kind}", f"doc-{doc:03d}"))
            index += 1
    return rows


def _embed_fn(abstain: set[str] = frozenset()) -> Any:
    async def embed_fn(text: str) -> list[float] | None:
        if text in abstain:
            return None
        return _vec(text)

    return embed_fn


def test_chao2_forms() -> None:
    assert sm.chao2_estimate(10, 4, 2, 20) == 10 + 16 / 4
    corrected = sm.chao2_estimate(10, 3, 0, 20)
    assert corrected == 10 + ((19 / 20) * 3 * 2 / 2)
    assert sm.chao2_estimate(5, 0, 0, 10) == 5


def test_incidence_coverage_forms() -> None:
    assert sm.incidence_coverage(0, 0, 30, 20) == 1.0
    q1, q2, u, t = 2, 3, 40, 10
    expected = 1.0 - (2 / 40) * ((9 * 2) / (9 * 2 + 2 * 3))
    assert sm.incidence_coverage(q1, q2, u, t) == expected
    expected7e = 1.0 - (1 / 5) * ((4 * 0) / (4 * 0 + 2))
    assert sm.incidence_coverage(1, 0, 5, 5) == expected7e
    assert sm.incidence_coverage(1, 0, 0, 5) == 0.0


def test_verdict_bands() -> None:
    assert sm.scope_verdict(10, 0.95) == ("insufficient_data", False)
    assert sm.scope_verdict(30, 0.95) == ("saturated", True)
    assert sm.scope_verdict(30, 0.50) == ("still_yielding", True)
    assert sm.scope_verdict(60, 0.90) == ("saturated", False)
    assert sm.scope_verdict(60, 0.89) == ("still_yielding", False)


def test_bootstrap_is_seeded_and_stable() -> None:
    sets = [frozenset({0, 1}), frozenset({1, 2}), frozenset({2, 3})]
    first = sm.bootstrap_coverage_ci(sets, 4)
    second = sm.bootstrap_coverage_ci(sets, 4)
    assert first == second
    assert 0.0 <= first[0] <= first[1] <= 1.0


async def test_saturated_world() -> None:
    rows = _world(60, [f"type{i}" for i in range(5)], introduce_first=10)
    info = {"model": "f", "model_revision": "1", "dimensions": DIM}
    envelope = await build_saturation(rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info=info)
    overall = envelope["scopes"][0]
    assert envelope["status"] == "success"
    assert overall["verdict"] == "saturated"
    assert overall["tentative"] is False
    assert overall["verdict_stable"] is True
    assert overall["q1"] == 0
    assert overall["coverage"] == 1.0
    assert "No singleton claim types remain" in str(overall["note"])


async def test_insufficient_world_refuses_verdict() -> None:
    rows = _world(10, ["a", "b"], introduce_first=5)
    envelope = await build_saturation(rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={})
    assert envelope["status"] == "insufficient_data"
    for scope in envelope["scopes"]:
        assert scope["verdict"] == "insufficient_data"
        assert int(scope["documents"]) < sm.MIN_UNITS


async def test_tentative_band_marks_wide_interval() -> None:
    rows = _world(30, [f"type{i}" for i in range(5)], introduce_first=10)
    envelope = await build_saturation(rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={})
    overall = envelope["scopes"][0]
    assert overall["verdict"] == "saturated"
    assert overall["tentative"] is True
    assert "tentative" in str(overall["note"])


async def test_excluded_vectors_are_counted() -> None:
    rows = _world(25, ["a", "b", "c"], introduce_first=3)
    envelope = await build_saturation(
        rows, tau_dup=0.85, embed_fn=_embed_fn(abstain={rows[0]["text"]}), embedder_info={}
    )
    overall = envelope["scopes"][0]
    assert overall["n_vectors_excluded"] >= 1


async def test_unlinked_documents_get_none_bucket() -> None:
    rows = _world(24, ["a", "b", "c"], introduce_first=3)
    for row in rows[:5]:
        row["project_id"] = "p-1"
    envelope = await build_saturation(rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={})
    scope_ids = {str(s["scope_id"]) for s in envelope["scopes"]}
    assert "none" in scope_ids and "p-1" in scope_ids


async def test_envelopes_are_deterministic() -> None:
    rows = _world(30, ["a", "b", "c"], introduce_first=5)
    first = await build_saturation(rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={"m": 1})
    second = await build_saturation(
        rows, tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={"m": 1}
    )
    assert first == second


async def test_empty_corpus_is_honest() -> None:
    envelope = await build_saturation([], tau_dup=0.85, embed_fn=_embed_fn(), embedder_info={})
    assert envelope["status"] == "insufficient_data"
    assert envelope["scopes"] and envelope["clusters_top"] == []
