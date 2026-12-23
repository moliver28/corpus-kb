"""R5 lexical arm study runner (issue #196, desk-research item R5).

Runs the candidate Postgres FTS query parsers (current ``plainto_tsquery``
against ``websearch_to_tsquery``) over the 52-query retrieval fixture
through the shared ``research.retrieval.ranked_children`` seam. The
lexical arm is isolated with an abstaining embedder (dense arm skips), so
the comparison measures the lexical arm alone with no Ollama call.

The runner creates one throwaway Postgres database, applies the schema,
seeds the fixture read models, scores the family twice for a
reproducibility check, and reports ``compare_all`` effect sizes with
Holm-corrected significance. A challenger is adopted only on a
significant positive nDCG@10 outcome across at least 30 queries.

Print the JSON report (or write it with ``--json-out``):

    uv run --no-sync python scripts/lexical_arm_study.py \
        --json-out findings/lexical-arm-r5.json

Postgres roles come from the environment like the research harness:
``POSTGRES_HOST``/``POSTGRES_PORT``/``POSTGRES_USER``/``POSTGRES_PASSWORD``
(app role) and ``POSTGRES_SUPERUSER``/``POSTGRES_SUPERUSER_PASSWORD``
(admin role for create/drop database and extensions).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import asyncpg
import bench_storage_stores as stores
import lexical_arm_study_seed as seed

from corpus_kb.research.lexical_study import (
    DEFAULT_ALPHA,
    DEFAULT_K,
    MIN_QUERIES,
    STATUS_INSUFFICIENT_DATA,
    LexicalOnlyEmbedder,
    LexicalStudyResult,
    StudyQuery,
    evaluate_lexical_arms,
)

GIN_NOTE = (
    "GIN index parameters (fastupdate, gin_pending_list_limit, "
    "gin_fuzzy_search_limit) change scan and write cost, not tsquery match "
    "or ts_rank output; they cannot produce a ranking win."
)
PG_TEXTSEARCH_NOTE = (
    "pg_textsearch-style BM25 extensions are benchmark-only in this repo "
    "(scripts/bench_pg_textsearch.py); native Postgres FTS stays the default "
    "unless installed and measured. ParadeDB pg_search is AGPL and banned."
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--alpha", type=float, default=DEFAULT_ALPHA)
    parser.add_argument("--min-queries", type=int, default=MIN_QUERIES)
    parser.add_argument(
        "--runs", type=int, default=2, help="repeat runs for the reproducibility check"
    )
    parser.add_argument("--json-out", default="", help="write the report JSON to this path")
    return parser.parse_args(argv)


async def probe_environment(pool: asyncpg.Pool) -> dict[str, object]:
    """Record the server FTS config, GIN settings, and extension state."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT name, setting FROM pg_settings WHERE name = ANY($1::text[])",
            [
                "default_text_search_config",
                "gin_pending_list_limit",
                "gin_fuzzy_search_limit",
            ],
        )
        settings = {str(row["name"]): str(row["setting"]) for row in rows}
        version = await conn.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'pg_textsearch'"
        )
        gin_indexes = await conn.fetchval(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'"
            " AND tablename IN ('research_units', 'research_exchanges')"
            " AND lower(indexdef) LIKE '%using gin%'"
        )
    return {
        "default_text_search_config": settings.get("default_text_search_config"),
        "gin_pending_list_limit": settings.get("gin_pending_list_limit"),
        "gin_fuzzy_search_limit": settings.get("gin_fuzzy_search_limit"),
        "research_fts_gin_indexes": int(gin_indexes or 0),
        "extensions": {
            "pg_textsearch": str(version) if version else "not_installed",
            "pg_search": "banned (AGPL); never benchmarked",
        },
    }


async def _evaluate(
    pool: asyncpg.Pool, queries: tuple[StudyQuery, ...], args: argparse.Namespace
) -> LexicalStudyResult:
    return await evaluate_lexical_arms(
        pool,
        LexicalOnlyEmbedder(),
        queries,
        tenant_id=seed.TENANT_ID,
        project_id=seed.PROJECT_ID,
        k=args.k,
        alpha=args.alpha,
        min_queries=args.min_queries,
    )


async def run_study(args: argparse.Namespace) -> dict[str, object]:
    """Prepare the scratch DB, seed, score, and assemble the report."""
    base_dsn, super_dsn, user = stores.pg_env()
    db_name = f"corpus_kb_r5_study_{os.getpid()}"
    await stores.pg_prepare(base_dsn, super_dsn, user, db_name)
    pool = await asyncpg.create_pool(f"{base_dsn}/{db_name}", min_size=1, max_size=2)
    try:
        fixture = await seed.seed_study_fixture(pool)
        results = [await _evaluate(pool, fixture.queries, args) for _ in range(max(1, args.runs))]
        result = results[0]
        reproduced = all(item.to_dict() == result.to_dict() for item in results[1:])
        if not reproduced:
            result = replace(
                result,
                status=STATUS_INSUFFICIENT_DATA,
                adopted=None,
                reason="repeated runs disagreed; the result is not reproducible",
            )
        environment = await probe_environment(pool)
    finally:
        await pool.close()
        await stores.pg_drop(super_dsn, db_name)
    extensions = environment.get("extensions")
    pg_textsearch = (
        extensions.get("pg_textsearch") if isinstance(extensions, dict) else "not_installed"
    )
    return {
        "study": "R5 lexical arm evaluation (issue #196)",
        "fixture": {
            "path": seed.SOURCE_LABEL,
            "sha256": fixture.fixture_sha256,
            "labels_sha256": fixture.labels_sha256,
            "units": fixture.n_units,
            "exchanges": fixture.n_exchanges,
        },
        "environment": environment,
        "runs": max(1, args.runs),
        "reproduced": reproduced,
        "result": result.to_dict(),
        "adopted": result.adopted,
        "defaults_changed": False,
        "gin_index_parameters": {
            "research_fts_gin_indexes": environment["research_fts_gin_indexes"],
            "status": "no_ranking_effect",
            "note": GIN_NOTE,
        },
        "pg_textsearch_style": {
            "status": str(pg_textsearch or "not_installed"),
            "note": PG_TEXTSEARCH_NOTE,
            "insufficient_data": True,
        },
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = asyncio.run(run_study(args))
    except Exception as exc:  # unreachable DB or fixture error is a real failure
        print(json.dumps({"status": "error", "reason": str(exc)}, indent=2))
        return 1
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
