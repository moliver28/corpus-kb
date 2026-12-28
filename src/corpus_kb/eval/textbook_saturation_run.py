"""Offline saturation probes over one stored textbook index.

The runner ingests the book once with the plan on (the precision-round
arm), reads the coverage rows off the run envelope, then scores the
stored vectors: int8 fidelity, exhaustiveness residuals, the re-based
discovery curve, and the 2026-12-27 scoreboard rows. Record only:
every threshold is PROPOSED; exit 0 means the probes all ran. The
DuckDB file is this runner's throwaway index (one file, one backend).
The index reference comes from ``--index-reference`` or the book's own
back-of-book index; with neither, reference rows are null with reason
code ``no_golden_book``, never zeros.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from corpus_kb.eval.textbook_index_reference import IndexReference, normalize_headword, parse_index
from corpus_kb.eval.textbook_insight_e2e import arm_config, ensure_ollama
from corpus_kb.eval.textbook_insight_eval import load_insight_rows
from corpus_kb.eval.textbook_saturation_cover import concept_prototypes
from corpus_kb.eval.textbook_saturation_frame import ConceptEntity
from corpus_kb.eval.textbook_saturation_scoreboard import build_scoreboard, print_scoreboard
from corpus_kb.research.textbook_saturation import (
    first_mention_counts,
    int8_fidelity,
    residual_bands,
    saturation_curve,
)


async def _load_concept_rows(store: Any, tenant_id: str, document_id: str) -> list[tuple[str, str]]:
    """The document's Concept entities: (entity_id, name) pairs."""
    rows = await store.fetch(
        "SELECT entity_id, name FROM entities"
        " WHERE tenant_id = $1 AND source_document_id = $2 AND entity_type = 'Concept'",
        tenant_id,
        document_id,
    )
    return [(str(row["entity_id"]), str(row["name"])) for row in rows]


async def _saturation_report(
    store: Any,
    tenant_id: str,
    document_id: str,
    coverage: Mapping[str, Any],
    *,
    plan: Any = None,
    reference: IndexReference | None = None,
    embedder: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the three probes and the scoreboard over the stored index."""
    rows = await store.fetch(
        "SELECT v.chunk_id, v.embedding FROM chunks_vectors v"
        " JOIN chunks c ON v.chunk_id = c.chunk_id"
        " WHERE c.tenant_id = $1 AND c.doc_id = $2 ORDER BY c.chunk_index",
        tenant_id,
        document_id,
    )
    vectors_by_chunk = {str(row["chunk_id"]): [float(x) for x in row["embedding"]] for row in rows}
    positions = {chunk_id: index for index, chunk_id in enumerate(vectors_by_chunk)}
    insight = await load_insight_rows(store, tenant_id, document_id)
    concept_rows = await _load_concept_rows(store, tenant_id, document_id)
    name_by_entity = dict(concept_rows)
    mentions = [
        (
            normalize_headword(name_by_entity.get(relation.target_id, relation.target_id)),
            relation.chunk_id,
        )
        for relation in insight.relations
        if relation.relation_type == "MENTIONS" and relation.chunk_id is not None
    ]
    anchors = [
        (relation.target_id, relation.source_id, positions[relation.chunk_id])
        for relation in insight.relations
        if relation.relation_type == "MENTIONS" and relation.chunk_id in positions
    ]
    prototypes = concept_prototypes(vectors_by_chunk, mentions)
    chunk_vectors = list(vectors_by_chunk.values())
    counts = first_mention_counts(anchors)
    scoreboard = build_scoreboard(
        plan,
        insight.chunks,
        insight.relations,
        [ConceptEntity(entity_id, name) for entity_id, name in concept_rows],
        vectors_by_chunk,
        reference=reference,
        prototypes=prototypes,
        embedder=embedder,
    )
    return {
        "chunks_with_vectors": len(chunk_vectors),
        "concepts_prototyped": len(prototypes),
        "sections_measured": len(counts),
        "int8_fidelity": int8_fidelity(chunk_vectors),
        "residual_bands": residual_bands(chunk_vectors, list(prototypes.values())),
        "saturation_curve": saturation_curve(counts),
        "first_mention_counts": counts,
        "coverage": dict(coverage),
        "scoreboard": scoreboard,
    }


def _load_frozen_reference(path: Path) -> IndexReference:
    """Read a frozen index reference; a bad file stops the run with exit 2."""
    try:
        return IndexReference.from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"the index reference did not load: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _clean_work_dir(work_dir: Path) -> Path:
    """A fresh DuckDB path; stale files from an earlier run go."""
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / "saturation.duckdb"
    for stale in (db_path, work_dir / "saturation.duckdb.wal"):
        if stale.exists():
            stale.unlink()
    return db_path


def _arm(args: argparse.Namespace, db_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """The pooled arm config and the embedder facts the report names."""
    # The pooled arm is the recorded baseline (399,969 prompt tokens);
    # the late_chunking key stays off whether or not the extra installs.
    cfg = arm_config(True, db_path, args.parser, args.ollama_host)
    cfg["embedding"] = {**(cfg.get("embedding") or {}), "late_chunking": False}
    embedding_cfg = cfg.get("embedding") or {}
    embedder = {"model": embedding_cfg.get("model"), "dimensions": embedding_cfg.get("dimensions")}
    return cfg, embedder


def _book_plan_and_reference(
    pdf: Path, frozen_reference: IndexReference | None
) -> tuple[Any, IndexReference | None]:
    """The rebuilt plan and index reference; one page read feeds both.

    A book that does not open degrades both to None.
    """
    from corpus_kb.eval.textbook_plan_eval import build_plan
    from corpus_kb.eval.textbook_plan_golden_dump import book_page_texts

    opened = book_page_texts(pdf)
    if opened is None:
        return None, frozen_reference
    sha, bookmarks, texts = opened
    plan = build_plan(pdf.stem, sha, texts, bookmarks)
    if frozen_reference is not None:
        return plan, frozen_reference
    return plan, parse_index(bookmarks, texts, sha)


async def _run_once(
    pdf: Path, cfg: dict[str, Any], embedder: Mapping[str, Any], reference: IndexReference | None
) -> dict[str, Any]:
    """Migrate, ingest once, and score the report; ran False on failure."""
    from corpus_kb._setup.migrate import run_migrations
    from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store
    from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID
    from corpus_kb.tools.ingest_tools import ingest_file

    await run_migrations(config_conn_str(cfg))
    store = await open_pool_typed_store(config_conn_str(cfg))
    try:
        result = await ingest_file(str(pdf), store, cfg)
        tenant = str(result.get("tenant_id") or DEFAULT_TENANT_ID)
        document_id = str(result.get("document_id"))
        coverage = result.get("coverage")
        if result.get("status") != "success" or not isinstance(coverage, dict):
            return {"ran": False, "result": result}
        plan, reference = _book_plan_and_reference(pdf, reference)
        report = await _saturation_report(
            store,
            tenant,
            document_id,
            coverage,
            plan=plan,
            reference=reference,
            embedder=embedder,
        )
        return {
            "ran": True,
            "pdf": str(pdf),
            "status": result.get("status"),
            "embedding_mode": result.get("embedding_mode"),
            "report": report,
        }
    finally:
        await store.close()


def _print_plain(outcome: Mapping[str, Any]) -> None:
    """The plain report: one line per probe, then the scoreboard."""
    inner = outcome["report"]
    print(f"chunks with vectors: {inner['chunks_with_vectors']}")
    print(f"concepts prototyped: {inner['concepts_prototyped']}")
    print(f"int8 fidelity: {inner['int8_fidelity']}")
    print(f"residual bands: {inner['residual_bands']}")
    print(f"saturation curve: {inner['saturation_curve']}")
    print_scoreboard(inner["scoreboard"])


def main(argv: list[str] | None = None) -> int:
    """Ingest the book once (plan on) and run the probes; 0 = probes ran."""
    parser = argparse.ArgumentParser(
        description="Ingest one book with the plan on, then run the saturation probes."
    )
    parser.add_argument("--pdf", type=Path, required=True, help="The book to ingest.")
    parser.add_argument("--work-dir", type=Path, required=True, help="DuckDB file directory.")
    parser.add_argument("--parser", default="pypdf", help="The page parser (default pypdf).")
    parser.add_argument("--ollama-host", default=None, help="Override embedding.base_url.")
    parser.add_argument(
        "--index-reference",
        type=Path,
        default=None,
        help="Frozen index reference JSON; else parse the book's own index.",
    )
    parser.add_argument("--json", action="store_true", help="Print the JSON report.")
    args = parser.parse_args(argv)
    frozen = (
        _load_frozen_reference(args.index_reference.expanduser())
        if args.index_reference is not None
        else None
    )
    db_path = _clean_work_dir(args.work_dir.expanduser())
    cfg, embedder = _arm(args, db_path)
    ensure_ollama(cfg)
    outcome = asyncio.run(_run_once(args.pdf.expanduser(), cfg, embedder, frozen))
    if not outcome.get("ran"):
        print("the ingest did not complete; no probes ran", file=sys.stderr)
        print(json.dumps(outcome.get("result", {}), indent=2, sort_keys=True, ensure_ascii=False))
        return 1
    if args.json:
        print(json.dumps(outcome, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        _print_plain(outcome)
    return 0


if __name__ == "__main__":
    sys.exit(main())
