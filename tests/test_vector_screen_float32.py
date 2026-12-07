"""The W2-b float32 numeric pin for the vector screens (perf program).

Four pins over the screen family:

- float32 holds end to end: the loader keeps the stored float32 rows in
  one pass and the screen never upcasts to float64;
- the normalized matrix is computed once per screen (never per block);
- sort-order parity: total order, tiebreaks, and cutoff inclusion match
  the pre-W2-b float64 path exactly on fixed fixtures;
- blocked-matmul equivalence: max abs diff <= 1e-4 against the float64
  reference on a fixed seeded fixture, and 3-run stability within the
  same bound.

The W0 determinism amendment sets a documented 4-decimal tolerance for
value jitter; the total order and the cutoff rules carry no tolerance.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from corpus_kb.analysis import vectors
from corpus_kb.tools import vector_screen_tools

# ---------------------------------------------------------------------------
# Fakes and helpers


class _Row:
    """One fake stored row (float32, the storage seam's parsed shape)."""

    def __init__(self, chunk_id: str, vector: list[float]) -> None:
        self.chunk_id = chunk_id
        self.text = "text " + chunk_id
        self.vector = np.asarray(vector, dtype=np.float32)


def _patch_stored(monkeypatch: pytest.MonkeyPatch, rows: list[_Row]) -> None:
    async def fake_read(pg_pool: object, tenant_id: str) -> list[_Row]:
        return rows

    monkeypatch.setattr(vectors, "_read_stored", fake_read)


def _patch_screen_matrix(
    monkeypatch: pytest.MonkeyPatch, ids: list[str], rows: list[list[float]]
) -> None:
    matrix = np.asarray(rows, dtype=np.float64) if rows else np.zeros((0, 0))
    space = vectors.VectorSpace(ids=ids, matrix=matrix, excluded_zero_count=0)

    async def fake_load(pg_pool: object, tenant_id: str, config: Any) -> vectors.VectorSpace:
        return space

    monkeypatch.setattr(vector_screen_tools, "_load_vectors", fake_load)


def _unit_rows_float64(matrix: np.ndarray) -> np.ndarray:
    """The pre-W2-b normalize step, verbatim, in float64."""
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0.0, 1.0, norms)


def _reference_pairs(
    ids: list[str], rows: list[list[float]], threshold: float
) -> list[tuple[float, str, str]]:
    """The pre-W2-b duplicates scan (float64, blocked), verbatim."""
    matrix = np.asarray(rows, dtype=np.float64) if rows else np.zeros((0, 0))
    units = _unit_rows_float64(matrix)
    found: list[tuple[float, str, str]] = []
    for start in range(0, len(ids), 1024):
        sims = units[start : start + 1024] @ units.T
        for row_index, row in enumerate(sims):
            i = start + row_index
            for j in np.nonzero(row[:i] >= threshold)[0]:
                found.append((float(row[j]), ids[j], ids[i]))
    rounded = [(round(score, 6), id_i, id_j) for score, id_i, id_j in found]
    rounded.sort(key=lambda triple: (-triple[0], triple[1], triple[2]))
    return rounded


def _reference_distances(
    ids: list[str], rows: list[list[float]], k: int
) -> list[tuple[float, str]]:
    """The pre-W2-b outliers scan (float64, blocked), verbatim."""
    matrix = np.asarray(rows, dtype=np.float64)
    units = _unit_rows_float64(matrix)
    total = len(ids)
    effective_k = min(int(k), total - 1)
    out: list[tuple[float, str]] = []
    for start in range(0, total, 1024):
        sims = units[start : start + 1024] @ units.T
        for row_index, row in enumerate(sims):
            i = start + row_index
            row[i] = np.inf
            kth = float(np.partition(row, total - 1 - effective_k)[total - 1 - effective_k])
            out.append((1.0 - kth, ids[i]))
    rounded = [(round(distance, 6), chunk_id) for distance, chunk_id in out]
    rounded.sort(key=lambda pair: (-pair[0], pair[1]))
    return rounded


def _spy_unit_rows(monkeypatch: pytest.MonkeyPatch) -> list[tuple[np.dtype, np.dtype]]:
    """Count unit_rows calls and record the in/out dtypes."""
    calls: list[tuple[np.dtype, np.dtype]] = []
    original = vectors.unit_rows

    def spy(matrix: np.ndarray) -> np.ndarray:
        out = original(matrix)
        calls.append((matrix.dtype, out.dtype))
        return out

    monkeypatch.setattr(vectors, "unit_rows", spy)
    return calls


# ---------------------------------------------------------------------------
# float32 end to end


async def test_loader_keeps_float32_and_screen_never_upcasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storage rows are float32 at rest; the load keeps them and the
    screen's normalized matrix stays float32 (no float64 upcast)."""
    _patch_stored(
        monkeypatch,
        [_Row("c1", [3.0, 4.0]), _Row("c2", [6.0, 8.0]), _Row("c3", [0.0, 0.0])],
    )
    space = await vectors.load_tenant_vectors(pg_pool=None, tenant_id="t", config=None)
    assert space.matrix.dtype == np.float32
    calls = _spy_unit_rows(monkeypatch)

    async def fake_load(pg_pool: object, tenant_id: str, config: Any) -> vectors.VectorSpace:
        return space

    monkeypatch.setattr(vector_screen_tools, "_load_vectors", fake_load)
    out = await vector_screen_tools.duplicates_screen(None, None, "t", threshold=0.5)
    assert out["status"] == "success"
    assert calls == [(np.dtype("float32"), np.dtype("float32"))]


async def test_outliers_units_stay_float32(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_screen_matrix(monkeypatch, ["a", "b"], [[1.0, 0.0], [0.6, 0.8]])
    calls = _spy_unit_rows(monkeypatch)
    out = await vector_screen_tools.outliers_rank(None, None, "t", k=1)
    assert out["status"] == "success"
    assert calls == [(np.dtype("float32"), np.dtype("float32"))]


# ---------------------------------------------------------------------------
# computes-once: one normalized matrix per screen


async def test_duplicates_screen_normalizes_once_across_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three blocked scans over five rows still normalize exactly once."""
    monkeypatch.setattr(vector_screen_tools, "_BLOCK", 2)
    ids = ["a", "b", "c", "d", "e"]
    rows = [
        [1.0, 0.0, 0.0],
        [3.0, 4.0, 0.0],
        [0.0, 1.0, 0.0],
        [6.0, 8.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
    _patch_screen_matrix(monkeypatch, ids, rows)
    calls = _spy_unit_rows(monkeypatch)
    out = await vector_screen_tools.duplicates_screen(None, None, "t", threshold=0.79)
    assert out["status"] == "success"
    assert len(calls) == 1


async def test_outliers_rank_normalizes_once_across_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vector_screen_tools, "_BLOCK", 2)
    _patch_screen_matrix(
        monkeypatch, ["a", "b", "c", "z"], [[1.0, 0.0], [0.6, 0.8], [0.8, -0.6], [0.0, 1.0]]
    )
    calls = _spy_unit_rows(monkeypatch)
    out = await vector_screen_tools.outliers_rank(None, None, "t", k=2)
    assert out["status"] == "success"
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# sort-order parity with the pre-W2-b float64 path


async def test_duplicates_order_and_cutoff_match_float64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same pairs, same order, same cutoff as the float64 path.

    The fixture mixes a parallel pair (similarity 1), a tie at 0.8
    (id tiebreak), and an orthogonal pair below the threshold. A second
    fixture pins near-threshold inclusion on both sides of 0.98.
    """
    ids = ["a", "b", "c", "d", "e"]
    rows = [
        [1.0, 0.0, 0.0],
        [3.0, 4.0, 0.0],
        [0.0, 1.0, 0.0],
        [6.0, 8.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
    _patch_screen_matrix(monkeypatch, ids, rows)
    out = await vector_screen_tools.duplicates_screen(None, None, "t", threshold=0.79, limit=10)
    got = [(pair["similarity"], pair["chunk_id_i"], pair["chunk_id_j"]) for pair in out["pairs"]]
    expected = _reference_pairs(ids, rows, threshold=0.79)
    assert [entry[1:] for entry in got] == [entry[1:] for entry in expected]
    for (sim, _i, _j), (_rsim, _ri, _rj) in zip(got, expected, strict=True):
        assert abs(sim - _rsim) <= 1e-4

    near_ids = ["a", "b", "c"]
    near_rows = [[1.0, 0.0], [0.98, 0.198], [0.978, 0.2]]
    _patch_screen_matrix(monkeypatch, near_ids, near_rows)
    out = await vector_screen_tools.duplicates_screen(None, None, "t", threshold=0.98, limit=10)
    got = [(pair["similarity"], pair["chunk_id_i"], pair["chunk_id_j"]) for pair in out["pairs"]]
    expected = _reference_pairs(near_ids, near_rows, threshold=0.98)
    assert [entry[1:] for entry in got] == [entry[1:] for entry in expected]
    for (sim, _i, _j), (_rsim, _ri, _rj) in zip(got, expected, strict=True):
        assert abs(sim - _rsim) <= 1e-4


async def test_outliers_order_matches_float64(monkeypatch: pytest.MonkeyPatch) -> None:
    """Distance order, ties, and clamped k match the float64 path."""
    ids = ["a", "b", "c", "z"]
    rows = [[1.0, 0.0], [0.6, 0.8], [0.8, -0.6], [0.0, 1.0]]
    _patch_screen_matrix(monkeypatch, ids, rows)
    out = await vector_screen_tools.outliers_rank(None, None, "t", k=2, limit=10)
    got = [(row["knn_distance"], row["chunk_id"]) for row in out["outliers"]]
    expected = _reference_distances(ids, rows, k=2)
    assert [entry[1] for entry in got] == [entry[1] for entry in expected]
    for (dist, _cid), (rdist, _rcid) in zip(got, expected, strict=True):
        assert abs(dist - rdist) <= 1e-4


# ---------------------------------------------------------------------------
# blocked-matmul equivalence and 3-run stability


def test_blocked_matmul_matches_float64_within_1e_4() -> None:
    """The float32 blocked scan stays within 1e-4 of the float64 scan.

    A seeded 256x2560 fixture (the production schema width) crossed at
    32-row blocks (8 blocks) pins the whole similarity matrix, not one
    pair.
    """
    rows = np.random.default_rng(20261203).standard_normal((256, 2560))
    units32 = vectors.unit_rows(np.asarray(rows, dtype=np.float32))
    blocked = np.concatenate(
        [units32[start : start + 32] @ units32.T for start in range(0, 256, 32)]
    )
    units64 = _unit_rows_float64(np.asarray(rows, dtype=np.float64))
    reference = units64 @ units64.T
    worst = float(np.max(np.abs(blocked - reference)))
    assert worst <= 1e-4


async def test_screen_three_run_stability(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three runs on one process agree byte for byte (0 <= 1e-4)."""
    ids = ["a", "b", "c", "d", "e"]
    rows = [
        [1.0, 0.1, 0.0],
        [0.9, 0.2, 0.1],
        [0.0, 1.0, 0.2],
        [0.05, 0.95, 0.2],
        [1.0, 0.0, 0.3],
    ]
    _patch_screen_matrix(monkeypatch, ids, rows)
    runs = [
        await vector_screen_tools.duplicates_screen(None, None, "t", threshold=0.9)
        for _ in range(3)
    ]
    assert runs[0] == runs[1] == runs[2]
    outliers = [await vector_screen_tools.outliers_rank(None, None, "t", k=2) for _ in range(3)]
    assert outliers[0] == outliers[1] == outliers[2]
