"""Zero-drift rule 9: query results are deterministically ordered.

Two layers are pinned here:

* Unit: the query handler fuses its two arms with the pure Python port
  (handlers/query_fusion.py, an exact mirror of corpus.rrf_fusion
  migration 024). Stub arm rows with TIED fused scores must come out
  ordered by score DESC then chunk id ASC — the same output for every
  equivalent input. research/retrieval fuses with the same port since
  W3-f (in-process, both engines); its pins keep the same contract.
* SQL shape: every score-ordered ORDER BY across the query-handler modules
  (query_vector_arms.py + query_search_pg.py + query_handler.py +
  query_crud.py — the Wave-3 split of the pre-2026-10 single
  query_handler.py, plus the storage-portability §3.3 pure move of the PG
  arms into query_search_pg.py; query_fusion.py carries no SQL, its Python
  sort is pinned by tests/test_query_fusion.py and by the total-order unit
  below; query_handler.py keeps the fusion pin region and must stay at zero
  score-DESC clauses) and research/retrieval.py carries the chunk-id
  tiebreaker, and migration 024 pins the same order inside corpus.rrf_fusion.

All offline: no Postgres, no Ollama.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast
from uuid import UUID, uuid5

import pytest

from corpus_kb.domain.models import DEFAULT_TENANT_ID, SearchQuery
from corpus_kb.errors import MigrationMissingError
from corpus_kb.handlers.query_fusion import rrf_fuse
from corpus_kb.handlers.query_handler import QueryHandler
from corpus_kb.research.retrieval import _rrf

ROOT = Path(__file__).resolve().parent.parent

# Fixed namespace so the tiebreaker keys are stable across runs.
_DET_NAMESPACE = UUID("6f6f6f6f-6f6f-6f6f-6f6f-6f6f6f6f6f6f")


def _det_uuid(name: str) -> str:
    return str(uuid5(_DET_NAMESPACE, name))


# ============================================================================
# Part (a): stubbed conn, tied scores, shuffled input order
# ============================================================================


class _ScriptedConn:
    """Asyncpg stand-in: canned ARM rows, records SQL.

    The handler fuses in Python (handlers/query_fusion.py) — no
    corpus.rrf_fusion SQL is issued, so this stub scripts the vector and
    FTS arm outputs and the fusion runs for real over them.
    """

    def __init__(
        self,
        vector_rows: list[dict[str, object]] | None = None,
        fts_rows: list[dict[str, object]] | None = None,
    ) -> None:
        self.sql: list[str] = []
        self.vector_rows = vector_rows or []
        self.fts_rows = fts_rows or []

    async def execute(self, sql: str, *args: object) -> str:
        self.sql.append(sql)
        return "OK"

    async def fetch(self, sql: str, *args: object) -> list[dict[str, object]]:
        self.sql.append(sql)
        if "pgml.embed" in sql:
            return list(self.vector_rows)
        if "plainto_tsquery" in sql:
            return list(self.fts_rows)
        return []

    async def fetchrow(self, sql: str, *args: object) -> dict[str, object] | None:
        self.sql.append(sql)
        if "pg_extension" in sql:
            return {"extversion": "0.8.2"}
        return None

    def transaction(self):
        outer = self

        class _Tx:
            async def __aenter__(self) -> _ScriptedConn:
                outer.sql.append("BEGIN")
                return outer

            async def __aexit__(self, *exc: object) -> bool:
                outer.sql.append("COMMIT")
                return False

        return _Tx()


class _ScriptedPool:
    def __init__(self, conn: _ScriptedConn) -> None:
        self._conn = conn

    def acquire(self):
        outer = self

        class _Acquire:
            async def __aenter__(self) -> _ScriptedConn:
                return outer._conn

            async def __aexit__(self, *exc: object) -> bool:
                return False

        return _Acquire()


_CONFIG: dict[str, object] = {
    "embedding": {"provider": "pgml", "model": "nomic-embed-text"},
    "search": {"exclude_degraded": True, "reranker": "none"},
}


def _arm_row(chunk_id: str, score: float = 0.5) -> dict[str, object]:
    """One vector/FTS arm row (the fusion input shape the arms SELECT)."""
    return {
        "chunk_id": chunk_id,
        "text": f"text for {chunk_id[:8]}",
        "source": "stub",
        "doc_id": _det_uuid("doc"),
        "score": score,
    }


@pytest.mark.asyncio
async def test_handler_orders_tied_fused_rows_by_chunk_id() -> None:
    """Tied fused scores come out ordered by chunk id ASC.

    The vector hit and the rank-1 FTS hit each score 1/(rrf_k + 1) — a tie
    the pure fusion must break by chunk id, never by arm output order."""
    ids = [_det_uuid(f"chunk-{i}") for i in range(3)]
    conn = _ScriptedConn(
        vector_rows=[_arm_row(ids[2])],
        fts_rows=[_arm_row(ids[0]), _arm_row(ids[1])],
    )
    handler = QueryHandler(
        cast("object", _ScriptedPool(conn)), embedder=None, reranker=None, config=dict(_CONFIG)
    )
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=DEFAULT_TENANT_ID, k=3)
    )
    # ids[2] (vector rank 1) ties ids[0] (FTS rank 1) at 1/(rrf_k+1);
    # ids[1] (FTS rank 2) trails. Chunk id ASC decides the tie band.
    assert [str(r.chunk_id) for r in envelope.results] == [*sorted([ids[0], ids[2]]), ids[1]]


@pytest.mark.asyncio
async def test_handler_orders_mixed_scores_then_chunk_id() -> None:
    """Score DESC wins first; chunk id breaks the ties inside a score band.

    ids[2] is hit by BOTH arms (contributions sum per migration 024) and
    lands above the 1/(rrf_k+1) tie band of ids[3] and ids[0]."""
    ids = [_det_uuid(f"chunk-{i}") for i in range(4)]
    conn = _ScriptedConn(
        vector_rows=[_arm_row(ids[3]), _arm_row(ids[2])],
        fts_rows=[_arm_row(ids[0]), _arm_row(ids[2])],
    )
    handler = QueryHandler(
        cast("object", _ScriptedPool(conn)), embedder=None, reranker=None, config=dict(_CONFIG)
    )
    envelope = await handler.handle_search_with_meta(
        SearchQuery(query="housing", tenant_id=DEFAULT_TENANT_ID, k=4)
    )
    assert [str(r.chunk_id) for r in envelope.results] == [ids[2], *sorted([ids[0], ids[3]])]


def test_query_fusion_total_order_pin() -> None:
    """query_fusion.rrf_fuse (the handler's fusion port) returns the
    migration-024 total order — fscore DESC, then chunk id ASC — including
    the tie band, whatever the leg argument order."""
    ids = [_det_uuid(f"pin-{i}") for i in range(3)]
    dense = [
        {"chunk_id": cid, "text": "d", "source": "s", "doc_id": _det_uuid("doc"), "score": 0.1}
        for cid in ids
    ]
    lexical = [
        {"chunk_id": cid, "text": "l", "source": "s", "doc_id": _det_uuid("doc"), "score": 0.2}
        for cid in reversed(ids)
    ]
    for legs in ((lexical, dense), (dense, lexical)):
        fused = rrf_fuse(*legs, k=10)
        keys = [(-r.score, r.chunk_id) for r in fused]
        assert keys == sorted(keys)  # total order: fscore DESC, cid ASC
        assert len({r.chunk_id for r in fused}) == len(fused)


def test_rrf_orders_tied_rows_by_chunk_id() -> None:
    """research/retrieval._rrf: same contract, two input orders, one output.

    W3-f: the fusion is in-process (the pure port). Each leg ranks its
    single row first, so the two rows tie at 1/(rrf_k + 1) and ONLY the
    chunk id decides — whichever leg carried whichever id."""
    ids = [_det_uuid(f"unit-{i}") for i in range(3)]
    doc = _det_uuid("doc")

    def row(cid: str) -> dict[str, str | float]:
        return {"chunk_id": cid, "text": "t", "source": "", "doc_id": doc, "score": 0.02}

    def run(first: int, second: int) -> list[tuple[float, str]]:
        dense = [row(ids[first])]
        lexical = [row(ids[second])]
        fused = _rrf(dense, lexical, 100, 42)
        return [(float(item["score"]), str(item["chunk_id"])) for item in fused]

    tie = 1.0 / (42 + 1)
    assert run(2, 0) == run(0, 2) == [(tie, cid) for cid in sorted([ids[0], ids[2]])]


def test_rrf_pure_twin_matches_the_sql_fusion_port() -> None:
    """retrieval_duckdb.rrf_pure (the fusion twin name) must track the
    exact port of corpus.rrf_fusion: same order, same scores, and the same
    arm-metadata re-attachment retrieval._rrf applies (the shared W3-f
    implementation)."""
    from corpus_kb.research.retrieval_duckdb import rrf_pure

    ids = [_det_uuid(f"pure-{i}") for i in range(4)]
    meta = {
        "_key": "unit:1",
        "_kind": "answer",
        "_unit_id": 1,
        "_exchange_id": None,
        "_seq": 1,
        "_doc_id": _det_uuid("doc"),
    }
    dense = [dict(_arm_row(ids[3]), **meta), _arm_row(ids[0])]
    lexical = [_arm_row(ids[2]), _arm_row(ids[0]), _arm_row(ids[1])]

    fused = rrf_pure(dense, lexical, depth=100, rrf_k=60)
    port = rrf_fuse(lexical, dense, k=100, rrf_k=60)
    assert [(str(r.chunk_id), float(r.score)) for r in port] == [
        (str(row["chunk_id"]), float(row["score"])) for row in fused
    ]
    # The dense-only row (ids[3]) carries its arm metadata into the fusion,
    # exactly as retrieval._rrf re-attaches it in its one metadata pass.
    hit = next(row for row in fused if row["chunk_id"] == ids[3])
    for name, value in meta.items():
        assert hit[name] == value
    # Determinism (rule 9): the same legs fuse to the same output, twice;
    # both sides empty stays empty.
    assert rrf_pure(dense, lexical, depth=100, rrf_k=60) == fused
    assert rrf_pure([], [], 100, 60) == []


def test_fusion_reproduces_the_recorded_sql_output_bit_identically() -> None:
    """W3-f byte-identity pin (offline): the shipped fusion reproduces
    corpus.rrf_fusion output VERBATIM — same order, same fields, and
    scores bit-identical via IEEE-754 bytes (no tolerance).

    The expected rows were recorded from a live PostgreSQL 16 server with
    migration 024's body installed (verified before recording:
    ``ORDER BY fused.fscore DESC, a.cid ASC`` present, 006's
    ``first_appearance`` absent). The recording procedure lives in
    docs/research/perf-w3f/fusion_probe_after.py; the live exact-equality
    pin against the server runs in tests/test_rrf_sql.py.
    """
    import struct

    dense = [
        {
            "chunk_id": "6200fc9f-6838-5159-91f4-7255385e4c3f",
            "text": "recorded fixture row 0 of the W3-f identity pin",
            "source": "",
            "doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
            "score": 0.9,
            "_key": "unit:1",
            "_kind": "answer",
            "_unit_id": 1,
            "_exchange_id": None,
            "_seq": 0,
            "_doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
        },
        {
            "chunk_id": "4675ce18-e888-5653-a34d-b1c15fd92e61",
            "text": "recorded fixture row 1 of the W3-f identity pin",
            "source": "",
            "doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
            "score": 0.4,
            "_key": "unit:2",
            "_kind": "question",
            "_unit_id": 2,
            "_exchange_id": None,
            "_seq": 1,
            "_doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
        },
        {
            "chunk_id": "8083cee0-7ef4-5eaf-b613-06301c8e0782",
            "text": "recorded fixture row 4 of the W3-f identity pin",
            "source": "",
            "doc_id": "2a231d78-eccc-5967-8f40-7a9741610bd4",
            "score": 0.1,
            "_key": "unit:5",
            "_kind": "answer",
            "_unit_id": 5,
            "_exchange_id": None,
            "_seq": 4,
            "_doc_id": "2a231d78-eccc-5967-8f40-7a9741610bd4",
        },
    ]
    lexical = [
        {
            "chunk_id": "9b6b5dd4-e9ae-5d7c-914d-aa155b6b8f3a",
            "text": "recorded fixture row 2 of the W3-f identity pin",
            "source": "",
            "doc_id": "a663e2e8-066f-55f2-897c-a37a9138183a",
            "score": 0.7,
            "_key": "unit:3",
            "_kind": "answer",
            "_unit_id": 3,
            "_exchange_id": None,
            "_seq": 2,
            "_doc_id": "a663e2e8-066f-55f2-897c-a37a9138183a",
        },
        {
            "chunk_id": "6200fc9f-6838-5159-91f4-7255385e4c3f",
            "text": "recorded fixture row 0 of the W3-f identity pin",
            "source": "",
            "doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
            "score": 0.3,
            "_key": "unit:1",
            "_kind": "answer",
            "_unit_id": 1,
            "_exchange_id": None,
            "_seq": 0,
            "_doc_id": "45c99fd3-270c-55e7-b417-c95f67ed13f1",
        },
        {
            "chunk_id": "c2ae9681-fcc6-52c1-b20b-8babc2a87775",
            "text": "recorded fixture row 5 of the W3-f identity pin",
            "source": "",
            "doc_id": "2a231d78-eccc-5967-8f40-7a9741610bd4",
            "score": 0.2,
            "_key": "unit:6",
            "_kind": "question",
            "_unit_id": 6,
            "_exchange_id": None,
            "_seq": 5,
            "_doc_id": "2a231d78-eccc-5967-8f40-7a9741610bd4",
        },
    ]

    fused = _rrf(dense, lexical, 100, 60)

    # The SQL server order, verbatim: overlap row first (1/61 + 1/62), then
    # the single-leg ranks, with the 1/63 tie band ordered by chunk id ASC.
    expected_core = [
        (
            "6200fc9f-6838-5159-91f4-7255385e4c3f",
            "recorded fixture row 0 of the W3-f identity pin",
            "",
            "45c99fd3-270c-55e7-b417-c95f67ed13f1",
        ),
        (
            "9b6b5dd4-e9ae-5d7c-914d-aa155b6b8f3a",
            "recorded fixture row 2 of the W3-f identity pin",
            "",
            "a663e2e8-066f-55f2-897c-a37a9138183a",
        ),
        (
            "4675ce18-e888-5653-a34d-b1c15fd92e61",
            "recorded fixture row 1 of the W3-f identity pin",
            "",
            "45c99fd3-270c-55e7-b417-c95f67ed13f1",
        ),
        (
            "8083cee0-7ef4-5eaf-b613-06301c8e0782",
            "recorded fixture row 4 of the W3-f identity pin",
            "",
            "2a231d78-eccc-5967-8f40-7a9741610bd4",
        ),
        (
            "c2ae9681-fcc6-52c1-b20b-8babc2a87775",
            "recorded fixture row 5 of the W3-f identity pin",
            "",
            "2a231d78-eccc-5967-8f40-7a9741610bd4",
        ),
    ]
    expected_score_bytes = [
        bytes.fromhex("3fa0a6c92bff7560"),  # 1/61 + 1/62
        bytes.fromhex("3f90c9714fbcda3b"),  # 1/61
        bytes.fromhex("3f90842108421084"),  # 1/62
        bytes.fromhex("3f90410410410410"),  # 1/63 (tie)
        bytes.fromhex("3f90410410410410"),  # 1/63 (tie)
    ]
    assert [(r["chunk_id"], r["text"], r["source"], r["doc_id"]) for r in fused] == expected_core
    for row, raw in zip(fused, expected_score_bytes, strict=True):
        assert struct.pack(">d", float(row["score"])) == raw
    # The arm metadata rides the fusion exactly as recorded (the overlap
    # row's payload is identical on both sides here; the winner-row rule is
    # pinned by test_rrf_pure_twin_matches_the_sql_fusion_port).
    assert fused[0]["_key"] == "unit:1"
    assert fused[1]["_key"] == "unit:3"
    assert fused[3]["_key"] == "unit:5"
    assert fused[4]["_key"] == "unit:6"


# ============================================================================
# Part (b): SQL-shape audit — every score ORDER BY carries the tiebreaker
# ============================================================================


def _desc_order_by_clauses(path: Path) -> list[str]:
    """Whitespace-normalized score-ordered ORDER BY clauses.

    A clause starts at a line beginning with ``ORDER BY <expr> DESC,`` — the
    comma is the tiebreaker separator, so a bare (un-tiebroken) ``... DESC``
    never starts a clause and the exact-count assertions below fail instead.
    The inner ANN scans order by ascending distance, carry no DESC keyword,
    and are never collected. A clause runs to its trailing ``ASC`` key,
    absorbing continuation lines (the matryoshka arm wraps one line).
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    clauses: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("ORDER BY") and " DESC," in stripped:
            clause = stripped
            while not clause.endswith("ASC") and i + 1 < len(lines):
                i += 1
                clause = f"{clause} {lines[i].strip()}"
            clauses.append(re.sub(r"\s+", " ", clause))
        i += 1
    return clauses


def test_every_score_order_by_in_query_handler_carries_tiebreaker() -> None:
    # Wave-3 split + storage-portability §3.3 pure move: the single
    # pre-split query_handler.py is now several modules; the audit covers
    # ALL of them so the invariant set is unchanged (same 7 clauses, same
    # tiebreaker regex). query_search_pg.py is the PG arms' new home (the
    # lexical FTS clause moved there byte-identical); query_handler.py
    # keeps the fusion pin region and contributes zero clauses.
    # query_fusion.py is scanned too — it carries no SQL ORDER BY (the
    # fusion is a Python sort, pinned by tests/test_query_fusion.py and
    # the total-order unit above). query_stages.py, query_pipeline.py and
    # query_crud_reads.py complete the split's module set (reads there
    # order by name ASC or nothing at all — no score clause to pin).
    # Issue #281 split: the five vector-arm clauses moved byte-identical
    # from query_vector_arms.py into query_vector_pgml_arm.py and
    # query_vector_ollama_arm.py (the shim re-exports names, it carries
    # no SQL, so it stays in the scan and contributes zero clauses).
    clauses: list[str] = []
    for rel in (
        "src/corpus_kb/handlers/query_vector_arms.py",
        "src/corpus_kb/handlers/query_vector_pgml_arm.py",
        "src/corpus_kb/handlers/query_vector_ollama_arm.py",
        "src/corpus_kb/handlers/query_search_pg.py",
        "src/corpus_kb/handlers/query_handler.py",
        "src/corpus_kb/handlers/query_crud.py",
        "src/corpus_kb/handlers/query_context.py",
        "src/corpus_kb/handlers/query_fusion.py",
        "src/corpus_kb/handlers/query_stages.py",
        "src/corpus_kb/handlers/query_pipeline.py",
        "src/corpus_kb/handlers/query_crud_reads.py",
    ):
        clauses.extend(_desc_order_by_clauses(ROOT / rel))
    # Wave-D integration adds one RECENCY clause (not a score order): the
    # DuckDB list_documents arm carries created_at DESC with the doc_id ASC
    # tiebreaker, so the count is 8 and the tiebreak set gains doc_id. The
    # storage-layer engine arms keep their own pins (tests/test_duckdb_search.py).
    assert len(clauses) == 8, clauses  # 5 vector arms + FTS + search_similar + recency
    for clause in clauses:
        assert re.fullmatch(
            r"ORDER BY .+ DESC, (chunks\.chunk_id|c\.chunk_id|doc_id) ASC", clause
        ), clause


def test_every_score_order_by_in_retrieval_carries_tiebreaker() -> None:
    # Issue 232 dedup: one shared arm builder now lives in
    # retrieval_arms.py — the dense template (exact + ANN variants) and the
    # FTS arm contribute one clause each; retrieval.py carries no SQL.
    # retrieval_filters.py is scanned too (grain fragments must never grow
    # an untied score ORDER BY), mirroring the multi-file handler loop above.
    clauses: list[str] = []
    for rel in (
        "src/corpus_kb/research/retrieval_arms.py",
        "src/corpus_kb/research/retrieval_filters.py",
    ):
        clauses.extend(_desc_order_by_clauses(ROOT / rel))
    assert len(clauses) == 2, clauses  # shared dense arm + shared FTS arm
    keys = r"(candidate\.\{grain\.row_id\}|\{grain\.alias\}\.\{grain\.row_id\})"
    for clause in clauses:
        assert re.fullmatch(rf"ORDER BY .+ DESC, {keys} ASC", clause), clause


def _asc_order_by_clauses(path: Path) -> list[str]:
    """Whitespace-normalized ascending score-ordered ORDER BY clauses.

    The analytics_sql twin of :func:`_desc_order_by_clauses`: a clause starts
    at a line beginning with ``ORDER BY candidate.dist + 0`` (the exact ANN
    re-order outside the materialized CTE) and runs to its trailing ``ASC``
    key, absorbing continuation lines. The inner ANN scans (plain
    ``ORDER BY <vector> <=>``) never start a clause and are not collected.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    clauses: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("ORDER BY candidate.dist + 0"):
            clause = stripped
            while not clause.endswith("ASC") and i + 1 < len(lines):
                i += 1
                clause = f"{clause} {lines[i].strip()}"
            clauses.append(re.sub(r"\s+", " ", clause))
        i += 1
    return clauses


def test_context_proximity_order_carries_tiebreaker() -> None:
    """The /api/search/context distance ordering also ties (chunk n-1 vs n+1)
    and must carry the chunk-id tiebreaker. (handle_search_context moved to
    handlers/query_context.py in W8-3.)"""
    source = (ROOT / "src/corpus_kb/handlers/query_context.py").read_text(encoding="utf-8")
    assert re.search(
        r"ORDER BY ABS\(c\.chunk_index - \(\s*"
        r"SELECT chunk_index FROM chunks WHERE chunk_id = \$1\s*\)\) ASC, c\.chunk_id ASC",
        source,
    )


def test_every_score_order_by_in_analytics_sql_carries_tiebreaker() -> None:
    """The analytics KNN reads (research/analytics_sql.py) pin the same
    contract: exact distance ordering first, stable id ASC as the tiebreaker.
    Four unit-id reads and one exchange-id read exist; a new score ORDER BY
    without the id key fails here."""
    clauses = _asc_order_by_clauses(ROOT / "src/corpus_kb/research/analytics_sql.py")
    assert len(clauses) == 5, clauses  # 4 unit-id reads + 1 exchange-id read
    ids = r"(candidate\.unit_id|candidate\.exchange_id)"
    for clause in clauses:
        assert re.fullmatch(rf"ORDER BY candidate\.dist \+ 0, {ids} ASC", clause), clause


def test_migration_024_pins_fusion_tie_order() -> None:
    sql = (ROOT / "src/corpus_kb/migrations/024_rrf_fusion_tiebreak.sql").read_text(
        encoding="utf-8"
    )
    assert "ORDER BY fused.fscore DESC, a.cid ASC" in sql
    assert "CREATE OR REPLACE FUNCTION corpus.rrf_fusion" in sql
    # Migration history is append-only: 006 must keep its original body.
    sql_006 = (ROOT / "src/corpus_kb/migrations/006_rrf_fusion.sql").read_text(encoding="utf-8")
    assert "ORDER BY fused.fscore DESC, fs.first_appearance ASC" in sql_006


# ============================================================================
# Shared fusion-missing helper
# ============================================================================


def test_no_fusion_sql_remains_and_the_migration_missing_row_stays_mapped() -> None:
    """W3-f state: no code path can fail on a missing corpus.rrf_fusion.

    research/retrieval fuses in-process (the pure port), so the old
    missing-rrf_fusion helper is gone from search_settings — a dead error
    path must not survive (zero-drift hygiene). The migration_missing
    taxonomy row itself stays in errors.py: the type serves future
    migration-gated features and the HTTP/socket/CLI mapping is keyed on
    the string, not on a raiser.
    """
    from corpus_kb.research import search_settings

    assert not hasattr(search_settings, "missing_rrf_fusion_error")
    source = (ROOT / "src/corpus_kb/research/retrieval.py").read_text(encoding="utf-8")
    assert "missing_rrf_fusion_error" not in source
    assert "FROM corpus.rrf_fusion" not in source
    handler_source = (ROOT / "src/corpus_kb/handlers/query_handler.py").read_text(encoding="utf-8")
    assert "missing_rrf_fusion_error" not in handler_source
    assert "FROM corpus.rrf_fusion" not in handler_source
    # The taxonomy vocabulary survives: typed, mapped, remediation-capable.
    err = MigrationMissingError("migration X is not installed", remediation="run corpus-kb setup")
    assert err.error_type == "migration_missing"
    assert (err.http_status, err.socket_code, err.cli_exit) == (503, -32004, 3)
    assert err.__cause__ is None
    assert "corpus-kb setup" in err.remediation
