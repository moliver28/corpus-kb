"""Read-model inputs for the deductive run (todo 14).

Loads codable units with their three view vectors (A = answer unit, QA =
exchange, Q = question unit) and per-code theory (thresholds + exemplar
refs) from the research read models. All queries run inside a tenant
connection so FORCE RLS scopes every row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.dimensions import RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.projections.research._embed import _parse_pg_vector
from corpus_kb.rag.vector_check import is_usable_vector
from corpus_kb.storage.gateway import SqlConn, SqlGateway


@dataclass(frozen=True)
class UnitViews:
    """One codable unit with its three view vectors and exchange stance."""

    unit_id: int
    answer: list[float]
    qa: list[float]
    question: list[float]
    stance: str | None
    term_origin: str | None
    source_type: str | None = None
    text: str | None = None


def _vecs(value: Any) -> list[float]:
    return _parse_pg_vector(value) if value else []


_UNIT_VIEW_SQL = """
SELECT u.unit_id, u.embedding AS a_vec, x.embedding AS qa_vec,
       q.embedding AS q_vec, x.stance, x.term_origin, d.source_type, u.text
FROM research_units u
JOIN research_exchanges x
  ON x.exchange_id = u.exchange_id AND x.tenant_id = u.tenant_id
JOIN documents d
  ON d.doc_id = u.doc_id
LEFT JOIN LATERAL (
    SELECT embedding FROM research_units
    WHERE exchange_id = u.exchange_id AND tenant_id = u.tenant_id
      AND role_in_exchange IN ('question', 'main_question') AND embedding IS NOT NULL
    ORDER BY seq LIMIT 1
) q ON TRUE
WHERE u.tenant_id = $1 AND u.is_codable AND u.role_in_exchange = 'answer'
  AND u.embedding IS NOT NULL AND x.embedding IS NOT NULL
  AND ($2::uuid IS NULL OR u.project_id = $2::uuid)
"""

_GOLD_VIEW_SQL = """
SELECT u.embedding AS a_vec, x.embedding AS qa_vec, q.embedding AS q_vec,
       d.source_type
FROM research_units u
JOIN research_exchanges x
  ON x.exchange_id = u.exchange_id AND x.tenant_id = u.tenant_id
JOIN documents d
  ON d.doc_id = u.doc_id
LEFT JOIN LATERAL (
    SELECT embedding FROM research_units
    WHERE exchange_id = u.exchange_id AND tenant_id = u.tenant_id
      AND role_in_exchange IN ('question', 'main_question') AND embedding IS NOT NULL
    ORDER BY seq LIMIT 1
) q ON TRUE
WHERE u.tenant_id = $1 AND u.text_sha256::text = ANY($2::text[])
  AND u.embedding IS NOT NULL AND x.embedding IS NOT NULL
"""


async def load_unit_views(
    conn: SqlConn, tenant_id: UUID, project_id: UUID | None
) -> list[UnitViews]:
    rows = await conn.fetch(_UNIT_VIEW_SQL, str(tenant_id), str(project_id) if project_id else None)
    views: list[UnitViews] = []
    for row in rows:
        answer = _vecs(row["a_vec"])
        qa = _vecs(row["qa_vec"])
        # Zero vectors fail is_usable_vector and drop like NULL rows do.
        usable = is_usable_vector(answer, RESEARCH_EMBEDDING_DIMENSIONS) and is_usable_vector(
            qa, RESEARCH_EMBEDDING_DIMENSIONS
        )
        if not usable:
            continue
        question = _vecs(row["q_vec"])
        if question and not is_usable_vector(question, RESEARCH_EMBEDDING_DIMENSIONS):
            question = []  # a zero optional view counts as absent, like NULL
        views.append(
            UnitViews(
                unit_id=int(row["unit_id"]),
                answer=answer,
                qa=qa,
                question=question,
                stance=row["stance"],
                term_origin=row["term_origin"],
                source_type=row["source_type"],
                text=row["text"],
            )
        )
    return views


async def load_codes(
    conn: asyncpg.Connection | SqlGateway, tenant_id: UUID, version_id: UUID
) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT code_id, name, brief_definition, theory FROM code_registry
        WHERE tenant_id = $1 AND codebook_version_id = $2
        """,
        str(tenant_id),
        str(version_id),
    )
    codes: list[dict[str, Any]] = []
    for row in rows:
        theory = row["theory"]
        if isinstance(theory, str):
            theory = json.loads(theory or "{}")
        codes.append(
            {
                "code_id": str(row["code_id"]),
                "name": str(row["name"] or ""),
                "definition": str(row["brief_definition"] or ""),
                "theory": theory or {},
            }
        )
    return codes


async def load_gold_views(
    conn: SqlConn, tenant_id: UUID, refs: list[str]
) -> list[tuple[list[float], list[float], list[float], str]]:
    """Gold exemplar (answer, qa, question) views + their document source type."""
    if not refs:
        return []
    rows = await conn.fetch(_GOLD_VIEW_SQL, str(tenant_id), refs)
    gold: list[tuple[list[float], list[float], list[float], str]] = []
    for r in rows:
        answer = _vecs(r["a_vec"])
        qa = _vecs(r["qa_vec"])
        # Zero vectors fail is_usable_vector and drop like NULL rows do.
        usable = is_usable_vector(answer, RESEARCH_EMBEDDING_DIMENSIONS) and is_usable_vector(
            qa, RESEARCH_EMBEDDING_DIMENSIONS
        )
        if not usable:
            continue
        question = _vecs(r["q_vec"])
        if question and not is_usable_vector(question, RESEARCH_EMBEDDING_DIMENSIONS):
            question = []  # a zero optional view counts as absent, like NULL
        gold.append((answer, qa, question, str(r["source_type"])))
    return gold


def _ids_member(duck: bool, idx: str, column: str) -> str:
    """The id-set membership predicate per dialect (ANY vs list_contains)."""
    if duck:
        return f"list_contains({idx}::BIGINT[], {column})"
    return f"{column} = ANY({idx}::bigint[])"


async def load_unit_views_by_ids(
    conn: Any, tenant_id: UUID, unit_ids: list[int], duck: bool = False
) -> dict[int, tuple[list[float], list[float], list[float]]]:
    """A/QA/Q view vectors for specific units (promotion re-derivation input).

    The three-view SQL of this module filtered to given unit ids; units
    with incomplete (NULL or zero) views are omitted from the result.
    """
    if not unit_ids:
        return {}
    rows = await conn.fetch(
        f"""
        SELECT u.unit_id, u.embedding AS a_vec, x.embedding AS qa_vec,
               q.embedding AS q_vec
        FROM research_units u
        JOIN research_exchanges x
          ON x.exchange_id = u.exchange_id AND x.tenant_id = u.tenant_id
            LEFT JOIN LATERAL (
                SELECT embedding FROM research_units
                WHERE exchange_id = u.exchange_id AND tenant_id = u.tenant_id
                  AND role_in_exchange IN ('question', 'main_question')
                  AND embedding IS NOT NULL
                ORDER BY seq LIMIT 1
            ) q ON TRUE
            WHERE u.tenant_id = $1 AND {_ids_member(duck, "$2", "u.unit_id")}
              AND u.embedding IS NOT NULL AND x.embedding IS NOT NULL
        """,
        str(tenant_id),
        unit_ids,
    )
    result: dict[int, tuple[list[float], list[float], list[float]]] = {}
    for row in rows:
        a_vec = _parse_pg_vector(row["a_vec"]) if row["a_vec"] else None
        qa_vec = _parse_pg_vector(row["qa_vec"]) if row["qa_vec"] else None
        q_vec = _parse_pg_vector(row["q_vec"]) if row["q_vec"] else None
        # Zero vectors fail is_usable_vector and drop like NULL views do.
        # (No width test: the fixed-width embedding column pins the width.)
        if (
            a_vec
            and is_usable_vector(a_vec)
            and qa_vec
            and is_usable_vector(qa_vec)
            and q_vec
            and is_usable_vector(q_vec)
        ):
            result[int(row["unit_id"])] = (a_vec, qa_vec, q_vec)
    return result
