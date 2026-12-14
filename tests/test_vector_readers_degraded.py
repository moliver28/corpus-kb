"""Wave 7 per-reader tests: a zero-vector corpus reads like an empty one.

Every stored-vector reader excludes zero-vector rows the way it excludes
NULLs. The SQL stamp/zero-literal guards sit next to IS NOT NULL, and the
in-memory predicate is_usable_vector backstops pre-stamp rows. These tests
run without a live database; the DuckDB-backed per-reader tests live in
test_vector_readers_degraded_duck.py.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from test_classification_ops import FakePool

from corpus_kb.classification import engine as cls_engine
from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.handlers.query_integrity import is_all_zero
from corpus_kb.projections.embed_projection import EmbedChunksProjection
from corpus_kb.rag.vector_check import is_usable_vector, is_zero_vector
from corpus_kb.research import (
    analytics_runners,
    report_inputs,
    retrieval_arms,
    run_inputs,
)
from corpus_kb.research.retrieval_filters import ResearchQuery
from corpus_kb.tools import classification_tools

TENANT = "00000000-0000-0000-0000-000000000001"
PROJECT = "11111111-1111-1111-1111-111111111111"

HEAD_ON = {
    "analysis": {"classification": {"enabled": True, "tier": "head", "min_labels_per_class": 2}}
}

ZERO2 = [0.0, 0.0]
HEALTHY2 = [0.9, 0.1]
ZERO1024 = [0.0] * RESEARCH_EMBEDDING_DIMENSIONS
HEALTHY1024 = [1.0] + [0.0] * (RESEARCH_EMBEDDING_DIMENSIONS - 1)
ZERO2560 = [0.0] * EMBEDDING_DIMENSIONS
HEALTHY2560 = [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)


def _uuid(i: int) -> str:
    return "00000000-0000-0000-0000-" + f"{i:012d}"


def _seed_file(tmp_path, ids):
    payload = [
        {"chunk_id": cid, "label": "alpha" if i % 2 == 0 else "beta"} for i, cid in enumerate(ids)
    ]
    path = tmp_path / "seeds.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------------
# W7-1: the one predicate; is_all_zero delegates its scan (no fork).
# ---------------------------------------------------------------------------


def test_predicate_contract() -> None:
    assert is_usable_vector(None) is False
    assert is_usable_vector([]) is False
    assert is_usable_vector([0.0, 0.0]) is False
    assert is_usable_vector([0.0, 0.1]) is True
    assert is_usable_vector([0.0, 0.1], width=1) is False
    assert is_usable_vector([0.0, 0.1], width=2) is True
    assert is_zero_vector(None) is False
    assert is_zero_vector([]) is True
    for probe in (None, [], [0.0, 0.0], [0.0, 0.1]):
        assert is_all_zero(probe) == is_zero_vector(probe)


# ---------------------------------------------------------------------------
# Classification reader (chunks_vectors): stamp in SQL + backstop in memory.
# ---------------------------------------------------------------------------


async def test_classification_reader_drops_zero_rows() -> None:
    rows = [
        {"chunk_id": _uuid(1), "text": "healthy", "embedding": json.dumps(HEALTHY2)},
        {"chunk_id": _uuid(2), "text": "zero", "embedding": json.dumps(ZERO2)},
    ]
    read = await cls_engine.read_stored_vectors(FakePool(rows), TENANT)
    assert [v.chunk_id for v in read] == [_uuid(1)]
    assert await cls_engine.read_stored_vectors(FakePool([]), TENANT) == []


def test_classification_stamp_sits_next_to_is_not_null() -> None:
    assert "cv.embedding IS NOT NULL" in cls_engine._VECTOR_QUERY
    assert "cv.degraded = FALSE" in cls_engine._VECTOR_QUERY


async def test_classification_zero_corpus_matches_empty_corpus(tmp_path) -> None:
    # W7 parity holds at the W8-4 guard: both pools refuse before the fit,
    # so both read as the same honest "unavailable" envelope. The fit must
    # not blame the seed file for a degraded world.
    ids = [_uuid(i) for i in range(1, 5)]
    seed = _seed_file(tmp_path, ids)
    zero_rows = [{"chunk_id": cid, "text": "t", "embedding": json.dumps(ZERO2)} for cid in ids]
    zero = await classification_tools.classification_build(
        FakePool(zero_rows), config=HEAD_ON, tenant_id=TENANT, seed_file=seed
    )
    empty = await classification_tools.classification_build(
        FakePool([]), config=HEAD_ON, tenant_id=TENANT, seed_file=seed
    )
    assert zero == empty
    assert zero["status"] == "unavailable"
    assert zero["reason"] == cls_engine.ZERO_VECTOR_REASON
    assert zero["remedy"] == cls_engine.ZERO_VECTOR_REMEDY


# ---------------------------------------------------------------------------
# Analytics reader (research_units/exchanges): in-memory re-rank backstop.
# ---------------------------------------------------------------------------


class _SeqConn:
    """Answers fetch calls from a scripted list (the analytics DuckDB leg)."""

    def __init__(self, answers):
        self.answers = list(answers)

    async def fetch(self, query, *args):
        return self.answers.pop(0)


def _vector_row(unit_key, embedding):
    return {"unit_id": unit_key, "exchange_id": unit_key, "text": "t", "embedding": embedding}


def _embedding_literal(vector):
    return "[" + ",".join(str(float(v)) for v in vector) + "]"


async def test_residual_scan_zero_corpus_matches_empty() -> None:
    proto = HEALTHY1024
    zero_rows = [_vector_row(1, _embedding_literal(ZERO1024))]
    zero = await analytics_runners.residual_scan(
        _SeqConn([[(1,)], zero_rows]), [proto], 5, duck=True
    )
    empty = await analytics_runners.residual_scan(_SeqConn([[]]), [proto], 5, duck=True)
    assert zero == {}
    assert empty == {}
    assert zero == empty


async def test_uncoded_ranking_zero_corpus_matches_empty() -> None:
    proto = HEALTHY1024
    zero_rows = [_vector_row(1, _embedding_literal(ZERO1024))]
    zero = await analytics_runners.uncoded_units_ranking(
        _SeqConn([[(1,)], zero_rows]), [proto], 5, duck=True
    )
    empty = await analytics_runners.uncoded_units_ranking(_SeqConn([[]]), [proto], 5, duck=True)
    assert zero == []
    assert empty == []
    assert zero == empty


# ---------------------------------------------------------------------------
# Retrieval reader (Postgres dense arm + count probe): SQL zero guard.
# ---------------------------------------------------------------------------


class _CaptureConn:
    """Records fetch SQL text; the guard must ride the dense arm."""

    def __init__(self):
        self.captured = []

    async def fetch(self, query, *args):
        self.captured.append(query)
        return []

    async def fetchrow(self, query, *args):
        self.captured.append(query)
        return None


async def test_pg_dense_arm_carries_the_zero_guard() -> None:
    conn = _CaptureConn()
    q = ResearchQuery(query="grid", tenant_id=UUID(TENANT), project_id=UUID(PROJECT))
    dense, _fts = await retrieval_arms._child_arms(
        conn, HEALTHY1024, q, 5, retrieval_arms._UNIT_GRAIN
    )
    assert dense == []
    assert "l2_distance" in conn.captured[0]
    assert "::vector) > 0" in conn.captured[0]
    count_sql = retrieval_arms._COUNT_SQL.format(
        al="ru",
        emb_col="ru.embedding",
        zero=retrieval_arms._ZERO_LITERAL,
        filters="",
        joins="",
        table="research_units",
    )
    assert "l2_distance(ru.embedding::vector" in count_sql
    assert "IS NOT NULL" in count_sql


# ---------------------------------------------------------------------------
# View inputs (run/report/inductive): required views drop rows; optional
# question views come back absent, like NULL.
# ---------------------------------------------------------------------------


class _RowsConn:
    """Serves one fixed row list to the view-input readers."""

    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, query, *args):
        return self.rows


def _literal(vector):
    return "[" + ",".join(str(float(v)) for v in vector) + "]"


def _unit_row(unit_id, answer, qa, question):
    return {
        "unit_id": unit_id,
        "a_vec": _literal(answer),
        "qa_vec": _literal(qa),
        "q_vec": _literal(question),
        "stance": None,
        "term_origin": None,
        "source_type": "interview",
        "text": "t",
    }


async def test_run_inputs_drop_zero_required_views() -> None:
    rows = [
        _unit_row(1, ZERO1024, HEALTHY1024, HEALTHY1024),
        _unit_row(2, HEALTHY1024, HEALTHY1024, ZERO1024),
        _unit_row(3, HEALTHY1024, HEALTHY1024, HEALTHY1024),
    ]
    views = await run_inputs.load_unit_views(_RowsConn(rows), UUID(TENANT), None)
    assert [v.unit_id for v in views] == [2, 3]
    assert views[0].question == []
    assert views[1].question == list(HEALTHY1024)


async def test_run_inputs_gold_views_drop_zero_rows() -> None:
    rows = [
        _unit_row(1, ZERO1024, HEALTHY1024, HEALTHY1024),
        _unit_row(2, HEALTHY1024, HEALTHY1024, ZERO1024),
    ]
    gold = await run_inputs.load_gold_views(_RowsConn(rows), UUID(TENANT), ["s1"])
    assert len(gold) == 1
    assert gold[0][2] == []
    assert gold[0][3] == "interview"


async def test_report_gold_views_drop_zero_rows() -> None:
    rows = [
        {
            "sha": "a" * 64,
            "a_vec": _literal(ZERO1024),
            "qa_vec": _literal(HEALTHY1024),
            "source_type": "interview",
        },
        {
            "sha": "b" * 64,
            "a_vec": _literal(HEALTHY1024),
            "qa_vec": _literal(ZERO1024),
            "source_type": "interview",
        },
        {
            "sha": "c" * 64,
            "a_vec": _literal(HEALTHY1024),
            "qa_vec": _literal(HEALTHY1024),
            "source_type": "interview",
        },
    ]
    refs = ["a" * 64, "b" * 64]
    gold = await report_inputs.load_gold_views_typed(_RowsConn(rows), UUID(TENANT), refs)
    assert [row["sha"] for row in gold] == ["c" * 64]


async def test_run_inputs_views_drop_zero_rows_by_ids() -> None:
    rows = [
        _unit_row(1, ZERO1024, HEALTHY1024, HEALTHY1024),
        _unit_row(2, HEALTHY1024, HEALTHY1024, HEALTHY1024),
    ]
    read = await run_inputs.load_unit_views_by_ids(_RowsConn(rows), UUID(TENANT), [1, 2])
    assert list(read) == [2]


# ---------------------------------------------------------------------------
# W7-3: the embed projection stamps vector quality at build time.
# ---------------------------------------------------------------------------


class _StubEmbedder:
    """Deterministic batch embedder (the FakeEmbedder shape)."""

    model = "stub-model"

    def __init__(self, vectors):
        self._vectors = vectors

    def embed_batch(self, texts):
        return self._vectors


class _Gateway:
    """One-transaction gateway whose tx records every execute call."""

    def __init__(self, log):
        self.log = log

    def transaction(self, tenant_id):
        gateway = self

        @asynccontextmanager
        async def _one():
            tx = MagicMock()
            tx.execute = AsyncMock(side_effect=lambda q, *a: gateway.log.append((q, a)))
            yield tx

        return _one()


async def test_embed_projection_stamps_degraded_at_build_time() -> None:
    log = []
    gateway = _Gateway(log)
    calls = []

    class _Recorder:
        async def update_checkpoint(self, *args):
            calls.append("cp")

        async def record_failure(self, *args):
            calls.append("dlq")

    projection = EmbedChunksProjection(
        pool=None,
        embedder=_StubEmbedder([ZERO2560, HEALTHY2560]),
        checkpoint=_Recorder(),
        dlq=_Recorder(),
        gateway=gateway,
    )
    payload = {
        "chunk_texts": ["zero chunk", "healthy chunk"],
        "aggregate_id": str(uuid4()),
    }
    await projection.process_event(UUID(TENANT), uuid4(), "ChunksAdded", payload, datetime.now(UTC))
    stamps = [args[4] for query, args in log if "chunks_vectors" in query]
    assert stamps == [True, False]
    insert_sql = next(query for query, _args in log if "chunks_vectors" in query)
    assert "degraded" in insert_sql
    assert "degraded = $5" in insert_sql
    assert calls == ["cp"]


async def test_checkpoint_and_dlq_are_untouched_on_the_success_path() -> None:
    gateway = _Gateway([])
    calls = []

    class _Recorder:
        async def update_checkpoint(self, *args):
            calls.append("cp")

        async def record_failure(self, *args):
            calls.append("dlq")

    projection = EmbedChunksProjection(
        pool=None,
        embedder=_StubEmbedder([HEALTHY2560]),
        checkpoint=_Recorder(),
        dlq=_Recorder(),
        gateway=gateway,
    )
    payload = {"chunk_texts": ["ok"], "aggregate_id": str(uuid4())}
    await projection.process_event(UUID(TENANT), uuid4(), "ChunksAdded", payload, datetime.now(UTC))
    assert calls == ["cp"]
