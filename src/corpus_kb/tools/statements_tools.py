"""MCP/HTTP/socket/CLI handler for the statement-atom ops.

Every handler here is a thin envelope wrapper: the two W2 reads go
through :class:`corpus_kb.statements.store.StatementStore`; the claim
ops go through the ``corpus_kb.statements`` math modules — dry-run
only, nothing writes a row. Lazy imports keep module load light.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from ..errors import ValidationError
from ..utils.json_safe import json_safe
from .ingest_common import DEFAULT_TENANT_ID

__all__ = [
    "statements_list",
    "statements_logic",
    "statements_merge",
    "statements_saturation",
    "statements_timeline",
]

_EMPTY_LIMIT_REASON = "limit must be a positive integer."
_EMPTY_LIMIT_REMEDY = "Pass a whole number of 1 or more, then retry."
_WRITE_BLOCKED_REASON = (
    "Merge write mode is not shipped. Blockers: the #635 (AM-08) "
    "live-set policy and the #636 (AM-10) gold-pair tau_dup re-fit."
)
_WRITE_BLOCKED_REMEDY = "Run the dry run (the default). Read the plan. Then decide with the owner."


def _check_limit(limit: int) -> None:
    if not isinstance(limit, int) or limit < 1:
        raise ValidationError(_EMPTY_LIMIT_REASON, remediation=_EMPTY_LIMIT_REMEDY)


def _tau_dup(config: dict[str, object] | None) -> float:
    """The in-repo duplicate gate: ``research.inductive.tau_dup`` (existing
    knob, unchanged). Junk answers the shipped 0.85 default."""
    from ..utils.config_sections import mapping_section

    inductive = mapping_section(mapping_section(config, "research"), "inductive")
    raw = inductive.get("tau_dup", 0.85)
    if isinstance(raw, (int, float)) and 0.0 < float(raw) < 1.0:
        return float(raw)
    return 0.85


def _uncertainty(config: dict[str, object] | None) -> tuple[str, str]:
    """The locked NLI judge endpoint (the same read conflicts_scan uses)."""
    from ..utils.config_sections import mapping_section

    uncertainty = mapping_section(mapping_section(config, "coding"), "uncertainty")
    model = str(uncertainty.get("model") or "qwen3:4b")
    base_url = str(uncertainty.get("base_url") or "http://localhost:11434")
    return model, base_url


def _embed_fn(
    pg_pool: asyncpg.Pool, config: dict[str, object] | None, tenant_id: str
) -> Callable[[str], Awaitable[list[float] | None]]:
    """The op-time vector seam (cached embed path, 1024-dim)."""
    holder: dict[str, Any] = {}

    async def embed_fn(text: str) -> list[float] | None:
        if "embedder" not in holder:
            from ..projections.research._embed import ResearchEmbedder
            from ..rag.embedder_factory import create_embedder

            holder["embedder"] = ResearchEmbedder(pg_pool, create_embedder(config, pg_pool))
        return await holder["embedder"].embed_cached(tenant_id, text)

    return embed_fn


def _judge_fn(config: dict[str, object] | None) -> Callable[[str, str], Awaitable[str]]:
    """The locked pairwise NLI seam (verdict words only, never scores)."""
    model, base_url = _uncertainty(config)

    async def judge(premise: str, hypothesis: str) -> str:
        from ..analysis import nli_contract

        prompt = nli_contract.build_pairwise_prompt(premise, hypothesis)
        return await nli_contract.judge_verdict(prompt, model, base_url)

    return judge


def _min_signals(config: dict[str, object] | None) -> int:
    """The weak-supervision floor: ``analysis.labeling.min_signals``."""
    from ..utils.config_sections import mapping_section

    labeling = mapping_section(mapping_section(config, "analysis"), "labeling")
    raw = labeling.get("min_signals", 3)
    return int(raw) if isinstance(raw, int) and raw > 0 else 3


def _by_project(rows: list[dict[str, Any]], project_id: str | None) -> list[dict[str, Any]]:
    """The master-topology project lens; unlinked rows ride ``none``."""
    if not project_id:
        return rows
    return [row for row in rows if str(row.get("project_id") or "none") == project_id]


async def statements_list(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    template_id: str | None = None,
    document_id: str | None = None,
    limit: int = 50,
) -> dict[str, object]:
    """Newest-first page of statement atoms.

    Live-set policy (#635): show-with-state — retired rows stay in the page
    with their ``superseded_by`` marker. Deterministic order, snapshot-stable.
    """
    from ..statements import StatementStore

    _check_limit(limit)
    store = StatementStore(pg_pool, tenant_id)
    rows = await store.list_statements(
        pg_pool, template_id=template_id, document_id=document_id, limit=limit
    )
    # Every surface serializes this envelope: datetimes become strings here.
    return {"status": "success", "statements": [json_safe(row) for row in rows], "count": len(rows)}


async def statements_timeline(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    text_query: str | None = None,
    limit: int = 200,
) -> dict[str, object]:
    """Chronological statement history — the belief-history view.

    Live-set policy (#635): show-with-state — retired claims stay visible with
    their supersede marker. Ordered by ``COALESCE(valid_at, observed_at) ASC``.
    """
    from ..statements import StatementStore

    _check_limit(limit)
    store = StatementStore(pg_pool, tenant_id)
    rows = await store.statements_timeline(pg_pool, text_query=text_query, limit=limit)
    return {"status": "success", "statements": [json_safe(row) for row in rows], "count": len(rows)}


async def statements_saturation(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    project_id: str | None = None,
    template_id: str | None = None,
) -> dict[str, object]:
    """Chao2 richness plus incidence coverage. Read-only; thin data is honest.

    Live-set policy (#635): retired rows are excluded — the counts read live
    atoms only, so a retired claim never inflates the numbers.
    """
    from ..statements.saturation import build_saturation, fetch_saturation_rows

    tau = _tau_dup(config)
    rows = _by_project(
        await fetch_saturation_rows(pg_pool, tenant_id, template_id=template_id), project_id
    )
    if not rows:
        info: dict[str, object] = {"model": None, "model_revision": None, "dimensions": 1024}

        async def embed_fn(text: str) -> list[float] | None:
            return None

        return await build_saturation(rows, tau_dup=tau, embed_fn=embed_fn, embedder_info=info)
    from ..projections.research._embed import RESEARCH_DIMENSIONS, ResearchEmbedder
    from ..rag.embedder_factory import create_embedder

    embedder = ResearchEmbedder(pg_pool, create_embedder(config, pg_pool))
    info = {
        "model": embedder.model,
        "model_revision": embedder.model_revision,
        "dimensions": RESEARCH_DIMENSIONS,
    }

    async def live_embed_fn(text: str) -> list[float] | None:
        return await embedder.embed_cached(tenant_id, text)

    return await build_saturation(rows, tau_dup=tau, embed_fn=live_embed_fn, embedder_info=info)


async def statements_merge(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    project_id: str | None = None,
    template_id: str | None = None,
    write: bool = False,
) -> dict[str, object]:
    """The dry-run merge plan. Write mode is refused; nothing writes."""
    from ..statements.merge import build_merge_plan, fetch_conflict_pairs, fetch_merge_rows

    if write:
        raise ValidationError(_WRITE_BLOCKED_REASON, remediation=_WRITE_BLOCKED_REMEDY)
    tau = _tau_dup(config)
    rows = _by_project(
        await fetch_merge_rows(pg_pool, tenant_id, template_id=template_id), project_id
    )
    conflict_pairs = await fetch_conflict_pairs(pg_pool, tenant_id)
    vectors: dict[str, list[float]] = {}
    judge = None
    if rows:
        embed_fn = _embed_fn(pg_pool, config, tenant_id)
        for row in rows:
            vector = await embed_fn(str(row.get("text", "")))
            if vector:
                vectors[str(row.get("statement_id", ""))] = vector
        judge = _judge_fn(config)
    return await build_merge_plan(rows, vectors, conflict_pairs, tau_dup=tau, nli=judge)


async def statements_logic(
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    operator: str | None = None,
    statement_a: str | None = None,
    statement_b: str | None = None,
) -> dict[str, object]:
    """One claim-logic operator; read-only envelope, no derived rows."""
    from ..statements.logic import build_logic

    return await build_logic(
        pg_pool,
        tenant_id,
        operator=str(operator or ""),
        statement_a_id=statement_a,
        statement_b_id=statement_b,
        judge=_judge_fn(config),
        embed_fn=_embed_fn(pg_pool, config, tenant_id),
        min_signals=_min_signals(config),
    )
