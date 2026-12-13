"""Live-set policy parity tests for superseded statements (issue #635).

Every consumer of the statements tables must state — and be tested on —
its treatment of superseded rows. The pinned policies:

=============== ==========================================
Consumer        Policy
=============== ==========================================
statements list SHOW-WITH-STATE
timeline        SHOW-WITH-STATE
saturation      EXCLUDED (SQL)
beliefs rebuild FILTERED (quarter weight, kept in history)
conflicts scan  EXCLUDED (SQL + cascade filter)
=============== ==========================================

The engine-backed tests seed one document, one chunk, and a live plus a
superseded statement in a throwaway database (``research_pool``), so
each consumer's exact treatment is asserted against real rows. They
skip honestly where no Postgres service exists. Nothing here writes
``superseded_by`` through any product write path: the test writes the
column directly, because no machine writer ships today (write mode is
refused — AM-08/AM-10).
"""

from __future__ import annotations

import hashlib
from typing import Any

from corpus_kb.beliefs.rebuild import build_evidence
from corpus_kb.conflicts import scan_statements

_TENANT = "00000000-0000-0000-0000-000000000003"

_LIVE_TEXT = "I like the new bus schedule a lot."
_STALE_TEXT = "I like the old bus schedule."


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _seed_pair(
    pool: Any,
    tenant: str,
    *,
    live_text: str,
    stale_text: str,
    source: str,
    confidence: float = 1.0,
    exchange_id: int | None = 777,
) -> tuple[str, str]:
    """Seed doc + chunk + live and stale statements; supersede the stale one.

    The UPDATE writes ``superseded_by`` directly — the pinned policies
    describe reads, and no machine writer ships today.
    """
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(pool, tenant) as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO documents (tenant_id, source, source_type)"
            " VALUES ($1, $2, 'text')"
            " ON CONFLICT (tenant_id, source) DO NOTHING",
            tenant,
            source,
        )
        doc_id = await conn.fetchval(
            "SELECT doc_id::text FROM documents WHERE tenant_id = $1 AND source = $2",
            tenant,
            source,
        )
        await conn.execute(
            "INSERT INTO chunks (tenant_id, doc_id, chunk_index, text, source_type)"
            " VALUES ($1, $2, 0, $3, 'text')"
            " ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING",
            tenant,
            doc_id,
            f"{live_text} {stale_text}",
        )
        chunk_id = await conn.fetchval(
            "SELECT chunk_id::text FROM chunks"
            " WHERE tenant_id = $1 AND doc_id = $2 AND chunk_index = 0",
            tenant,
            doc_id,
        )
        for text in (live_text, stale_text):
            await conn.execute(
                "INSERT INTO statements (tenant_id, chunk_id, document_id,"
                " statement_hash, text, template_id, template_version, entities,"
                " exchange_id, confidence, metadata)"
                " VALUES ($1, $2, $3, $4, $5, 'preference', 'v1', $6::jsonb, $7, $8,"
                " '{}'::jsonb)"
                " ON CONFLICT (tenant_id, statement_hash, chunk_id) DO NOTHING",
                tenant,
                chunk_id,
                doc_id,
                _hash(text),
                text,
                '[{"name": "bus schedule", "entity_type": "CONCEPT"}]',
                exchange_id,
                confidence,
            )
        live_id = await conn.fetchval(
            "SELECT statement_id::text FROM statements WHERE tenant_id = $1 AND text = $2",
            tenant,
            live_text,
        )
        stale_id = await conn.fetchval(
            "SELECT statement_id::text FROM statements WHERE tenant_id = $1 AND text = $2",
            tenant,
            stale_text,
        )
        await conn.execute(
            "UPDATE statements SET superseded_by = $2::uuid"
            " WHERE tenant_id = $1 AND statement_id = $3::uuid"
            " AND superseded_by IS NULL",
            tenant,
            live_id,
            stale_id,
        )
    return str(live_id), str(stale_id)


# ---------------------------------------------------------------------------
# Pure (engine-free) pins: run on every host.


async def test_scan_statements_drops_superseded_survivors() -> None:
    raw = [
        {
            "statement_id": "b",
            "text": _LIVE_TEXT,
            "template_id": "preference",
            "entity_names": ["bus schedule"],
            "valid_at": None,
            "observed_at": None,
            "superseded_by": None,
        },
        {
            "statement_id": "a",
            "text": _STALE_TEXT,
            "template_id": "preference",
            "entity_names": ["bus schedule"],
            "valid_at": None,
            "observed_at": None,
            "superseded_by": "b",
        },
    ]
    verdicts = await scan_statements(raw)
    touched = {v.statement_a_id for v in verdicts} | {v.statement_b_id for v in verdicts}
    assert touched == set()


def test_build_evidence_discounts_superseded_to_quarter_weight() -> None:
    rows = [
        {
            "statement_id": "b",
            "text": _LIVE_TEXT,
            "template_id": "preference",
            "confidence": 1.0,
            "entity_names": ["bus schedule"],
            "exchange_id": 777,
            "superseded_by": None,
            "conflicted": False,
            "observed_at": None,
        },
        {
            "statement_id": "a",
            "text": _STALE_TEXT,
            "template_id": "preference",
            "confidence": 1.0,
            "entity_names": ["bus schedule"],
            "exchange_id": 777,
            "superseded_by": "b",
            "conflicted": False,
            "observed_at": None,
        },
    ]
    bundles = build_evidence(rows)
    assert len(bundles) == 1
    items = bundles[0].items
    assert len(items) == 2
    weights = {item[1]: item[0].weight for item in items}
    assert weights["b"] == 1.0
    assert weights["a"] == 0.25


# ---------------------------------------------------------------------------
# Engine-backed parity: each consumer's exact treatment against real rows.


async def test_list_and_timeline_show_superseded_state(research_pool) -> None:
    from corpus_kb.tools.statements_tools import statements_list, statements_timeline

    live_id, stale_id = await _seed_pair(
        research_pool,
        _TENANT,
        live_text=_LIVE_TEXT,
        stale_text=_STALE_TEXT,
        source="liveset-history",
    )
    listed = await statements_list(research_pool, None, _TENANT, limit=100)
    rows = {str(row["statement_id"]): row for row in listed["statements"]}
    assert rows[stale_id]["superseded_by"] == live_id
    assert rows[live_id]["superseded_by"] is None
    timeline = await statements_timeline(research_pool, None, _TENANT, limit=100)
    t_rows = {str(row["statement_id"]): row for row in timeline["statements"]}
    assert t_rows[stale_id]["superseded_by"] == live_id
    assert t_rows[live_id]["superseded_by"] is None


async def test_saturation_excludes_the_superseded_row(research_pool) -> None:
    from corpus_kb.statements.saturation import fetch_saturation_rows

    live_id, stale_id = await _seed_pair(
        research_pool,
        _TENANT,
        live_text=_LIVE_TEXT,
        stale_text=_STALE_TEXT,
        source="liveset-saturation",
    )
    rows = await fetch_saturation_rows(research_pool, _TENANT)
    ids = {str(row["statement_id"]) for row in rows}
    assert live_id in ids
    assert stale_id not in ids


async def test_beliefs_rebuild_discounts_the_superseded_row(research_pool) -> None:
    from corpus_kb.beliefs.store import BeliefStore

    await _seed_pair(
        research_pool,
        _TENANT,
        live_text=_LIVE_TEXT,
        stale_text=_STALE_TEXT,
        source="liveset-beliefs",
    )
    summary = await BeliefStore(research_pool, _TENANT).rebuild()
    assert summary["status"] == "success"
    from corpus_kb.storage.tenant_conn import tenant_connection

    async with tenant_connection(research_pool, _TENANT) as conn:
        weights = await conn.fetch(
            "SELECT stance, weight FROM belief_revisions"
            " WHERE tenant_id = $1 AND belief_id IN"
            " (SELECT belief_id FROM beliefs WHERE tenant_id = $1)",
            _TENANT,
        )
    by_stance: dict[str, list[float]] = {}
    for row in weights:
        by_stance.setdefault(str(row["stance"]), []).append(float(row["weight"]))
    assert 0.25 in by_stance["positive"]
    assert 1.0 in by_stance["positive"]


async def test_conflicts_detector_scan_excludes_the_superseded_row(research_pool) -> None:
    from corpus_kb.conflicts import ConflictStore

    live_id, stale_id = await _seed_pair(
        research_pool,
        _TENANT,
        live_text=_LIVE_TEXT,
        stale_text=_STALE_TEXT,
        source="liveset-conflicts",
    )
    store = ConflictStore(research_pool, _TENANT)
    raw = await store.fetch_scan_rows()
    ids = {str(row["statement_id"]) for row in raw}
    assert live_id in ids
    assert stale_id not in ids
    verdicts = await scan_statements(raw)
    touched = {v.statement_a_id for v in verdicts} | {v.statement_b_id for v in verdicts}
    assert stale_id not in touched
