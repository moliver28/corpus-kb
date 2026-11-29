"""The screen stage-timing hook (perf-program W0-a, report-only).

The hook in ``analysis.vectors`` records load / convert / solve stage
seconds into one module dict when ``CORPUS_KB_BENCH_STAGES=1``. Unset,
the dict stays empty and the loader results are byte-identical — these
tests pin both sides of that contract.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from corpus_kb.analysis import vectors
from corpus_kb.tools import vector_screen_tools


class _Row:
    """One fake stored vector row (same shape as the screen tests use)."""

    def __init__(self, chunk_id: str, vector: list[float]) -> None:
        self.chunk_id = chunk_id
        self.text = "text " + chunk_id
        self.vector = np.asarray(vector, dtype=np.float32)


def _patch_stored(monkeypatch: pytest.MonkeyPatch, rows: list[_Row]) -> None:
    async def fake_read(pg_pool: object, tenant_id: str) -> list[_Row]:
        return rows

    monkeypatch.setattr(vectors, "_read_stored", fake_read)


def _arm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORPUS_KB_BENCH_STAGES", "1")
    vectors.bench_stages_reset()


# ---------------------------------------------------------------------------
# inert when unset


def test_hook_inert_when_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CORPUS_KB_BENCH_STAGES", raising=False)
    vectors.bench_stages_reset()
    _patch_stored(monkeypatch, [_Row("c1", [3.0, 4.0])])
    space, _texts = asyncio_run_load()
    assert space.ids == ["c1"]
    assert vectors.BENCH_STAGES == {}


def test_stage_context_manager_writes_nothing_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CORPUS_KB_BENCH_STAGES", raising=False)
    vectors.bench_stages_reset()
    with vectors.bench_stage("load"):
        pass
    assert vectors.BENCH_STAGES == {}


# ---------------------------------------------------------------------------
# records when set


def test_hook_records_load_and_convert_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _arm(monkeypatch)
    _patch_stored(monkeypatch, [_Row("c1", [3.0, 4.0]), _Row("c2", [0.0, 5.0])])
    space, _texts = asyncio_run_load()
    assert space.ids == ["c1", "c2"]
    assert vectors.BENCH_STAGES["load_s"] > 0.0
    assert vectors.BENCH_STAGES["convert_s"] > 0.0
    assert "solve_s" not in vectors.BENCH_STAGES


def test_screen_records_solve_stage_and_keeps_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _arm(monkeypatch)
    matrix = np.asarray([[3.0, 4.0], [6.0, 8.0]], dtype=np.float64)
    space = vectors.VectorSpace(ids=["c1", "c2"], matrix=matrix, excluded_zero_count=0)

    async def fake_load(pg_pool: object, tenant_id: str, config: object) -> vectors.VectorSpace:
        return space

    monkeypatch.setattr(vector_screen_tools, "_load_vectors", fake_load)
    envelope = asyncio.run(vector_screen_tools.duplicates_screen(None, tenant_id="t"))
    assert envelope["status"] == "success"
    assert len(envelope["pairs"]) == 1  # the two rows are parallel: one pair
    assert vectors.BENCH_STAGES["solve_s"] > 0.0


def test_hook_accumulates_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch)
    _patch_stored(monkeypatch, [_Row("c1", [3.0, 4.0])])
    asyncio_run_load()
    first = vectors.BENCH_STAGES["load_s"]
    asyncio_run_load()
    assert vectors.BENCH_STAGES["load_s"] >= first


def test_reset_clears_the_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch)
    _patch_stored(monkeypatch, [_Row("c1", [3.0, 4.0])])
    asyncio_run_load()
    assert vectors.BENCH_STAGES
    vectors.bench_stages_reset()
    assert vectors.BENCH_STAGES == {}


# ---------------------------------------------------------------------------


def asyncio_run_load() -> tuple[vectors.VectorSpace, dict[str, str]]:
    return asyncio.run(vectors.load_tenant_vectors_with_texts(None, "t", None))
