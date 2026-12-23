"""Seed the R5 lexical-arm study corpus on a throwaway Postgres database.

The corpus is the committed 26-exchange transcript fixture plus its 52
authored query labels (``tests/fixtures/research/retrieval_fixture.*``).
Rows are inserted straight into the research read models with NULL
embeddings: the study isolates the lexical arm through an abstaining
embedder, so no Ollama call or vector projection is needed. Labels map
each query to every fused child of its expected exchange (the exchange
child plus its answer/question units), the same child uuids the shared
rank seam emits.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import asyncpg

from corpus_kb.domain.transcript import ExchangeSpec
from corpus_kb.research.lexical_study_types import StudyQuery
from corpus_kb.research.linking import link_exchanges
from corpus_kb.research.retrieval_arms import _child_uuid
from corpus_kb.research.roles import map_roles
from corpus_kb.research.transcript_parser import parse_transcript

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "research" / "retrieval_fixture.md"
LABELS_PATH = REPO_ROOT / "tests" / "fixtures" / "research" / "retrieval_fixture.labels.json"
TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
PROJECT_ID = UUID("11111111-1111-1111-1111-111111111111")
DOC_ID = uuid5(NAMESPACE_URL, "corpus-kb:r5:retrieval_fixture")
SOURCE_LABEL = "tests/fixtures/research/retrieval_fixture.md"


@dataclass(frozen=True)
class SeededFixture:
    """The labeled study queries plus the corpus provenance hashes."""

    queries: tuple[StudyQuery, ...]
    fixture_sha256: str
    labels_sha256: str
    n_units: int
    n_exchanges: int


def _labels_pairs() -> list[dict[str, object]]:
    payload = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    pairs = payload.get("pairs")
    if not isinstance(pairs, list):
        raise ValueError("retrieval_fixture.labels.json carries no pairs list")
    return [dict(item) for item in pairs]


async def _insert_corpus(
    pool: asyncpg.Pool,
) -> tuple[dict[int, int], dict[int, int], list[ExchangeSpec]]:
    parsed = parse_transcript(FIXTURE_PATH)
    map_roles(parsed.turns)
    exchanges = link_exchanges(parsed.turns)
    unit_ids: dict[int, int] = {}
    exchange_ids: dict[int, int] = {}
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT set_config('app.current_tenant_id', $1, true)", str(TENANT_ID))
        await conn.execute(
            "INSERT INTO research_projects (project_id, tenant_id, name) VALUES ($1, $2, $3)",
            PROJECT_ID,
            TENANT_ID,
            "r5-lexical-study",
        )
        await conn.execute(
            "INSERT INTO documents"
            " (doc_id, tenant_id, source, source_type, project_id, title)"
            " VALUES ($1, $2, $3, 'interview', $4, 'retrieval_fixture')",
            DOC_ID,
            TENANT_ID,
            SOURCE_LABEL,
            PROJECT_ID,
        )
        for turn in parsed.turns:
            row = await conn.fetchrow(
                """
                INSERT INTO research_units
                (tenant_id, doc_id, project_id, seq, text, text_sha256,
                 role_in_exchange, is_codable, turn_type)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING unit_id
                """,
                TENANT_ID,
                DOC_ID,
                PROJECT_ID,
                turn.seq,
                turn.text,
                hashlib.sha256(turn.text.encode("utf-8")).hexdigest(),
                turn.role_in_exchange,
                turn.is_codable,
                turn.turn_type,
            )
            assert row is not None
            unit_ids[turn.seq] = int(row["unit_id"])
        for exchange in exchanges:
            q_ids = [unit_ids[seq] for seq in exchange.q_unit_seqs if seq in unit_ids]
            a_ids = [unit_ids[seq] for seq in exchange.a_unit_seqs if seq in unit_ids]
            question = " ".join(
                turn.text for turn in parsed.turns if turn.seq in exchange.q_unit_seqs
            )
            answer = " ".join(
                turn.text for turn in parsed.turns if turn.seq in exchange.a_unit_seqs
            )
            qa_text = f"Q: {question} A: {answer}" if question or answer else None
            row = await conn.fetchrow(
                """
                INSERT INTO research_exchanges
                (tenant_id, doc_id, seq, q_unit_ids, a_unit_ids, link_method,
                 link_confidence, link_score, question_text, qa_text, stance, term_origin)
                VALUES ($1, $2, $3, $4::bigint[], $5::bigint[], $6, $7, $8, $9, $10, $11, $12)
                RETURNING exchange_id
                """,
                TENANT_ID,
                DOC_ID,
                exchange.seq,
                q_ids,
                a_ids,
                exchange.link_method,
                exchange.link_confidence,
                exchange.link_score,
                question or None,
                qa_text,
                exchange.stance,
                exchange.term_origin,
            )
            assert row is not None
            exchange_id = int(row["exchange_id"])
            exchange_ids[exchange.seq] = exchange_id
            for seq in [*exchange.q_unit_seqs, *exchange.a_unit_seqs]:
                if seq in unit_ids:
                    await conn.execute(
                        "UPDATE research_units SET exchange_id = $1 WHERE unit_id = $2",
                        exchange_id,
                        unit_ids[seq],
                    )
    return unit_ids, exchange_ids, list(exchanges)


async def seed_study_fixture(pool: asyncpg.Pool) -> SeededFixture:
    """Insert the fixture corpus and return the labeled study queries."""
    unit_ids, exchange_ids, exchanges = await _insert_corpus(pool)
    relevant_by_exchange: dict[int, frozenset[str]] = {}
    for exchange in exchanges:
        ids = {_child_uuid(f"exchange:{exchange_ids[exchange.seq]}")}
        for seq in [*exchange.q_unit_seqs, *exchange.a_unit_seqs]:
            if seq in unit_ids:
                ids.add(_child_uuid(f"unit:{unit_ids[seq]}"))
        relevant_by_exchange[exchange.seq] = frozenset(ids)
    queries: list[StudyQuery] = []
    for pair in _labels_pairs():
        raw_expected = pair.get("expected_exchange_seq")
        if not isinstance(raw_expected, int) or isinstance(raw_expected, bool):
            raise ValueError("label expected_exchange_seq must be an integer")
        expected = raw_expected
        if expected not in relevant_by_exchange:
            raise ValueError(f"label names exchange seq {expected}, which was not seeded")
        queries.append(
            StudyQuery(
                query=str(pair["query"]),
                relevant=relevant_by_exchange[expected],
            )
        )
    return SeededFixture(
        queries=tuple(queries),
        fixture_sha256=hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
        labels_sha256=hashlib.sha256(LABELS_PATH.read_bytes()).hexdigest(),
        n_units=len(unit_ids),
        n_exchanges=len(exchange_ids),
    )
