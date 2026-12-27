"""Offline saturation probes over one stored textbook index (2026-12-26).

The runner ingests the book once with the plan on (the precision-round
arm), reads the coverage rows off the run envelope, and then scores the
stored vectors: int8 quantization fidelity, exhaustiveness residuals
against concept prototypes, and the concept-discovery curve. Record
only: every threshold is PROPOSED; exit 0 means the probes all ran.

The DuckDB file is this runner's own throwaway index; the vector read
uses the DuckDB ``chunks_vectors`` projection (one file, one backend
this round), the same way the insight E2E runner owns its arms.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from corpus_kb.eval.textbook_insight_e2e import arm_config, ensure_ollama
from corpus_kb.eval.textbook_insight_eval import load_insight_rows
from corpus_kb.research.exhaustiveness import unit_rows
from corpus_kb.research.textbook_saturation import (
    int8_fidelity,
    residual_bands,
    saturation_curve,
)


def _concept_prototypes(
    vectors_by_id: Mapping[Any, Sequence[float]],
    mentions: Sequence[tuple[Any, Any]],
) -> dict[Any, list[float]]:
    """One centroid per concept: the mean of its mentioning chunk vectors.

    ``mentions`` holds (concept, chunk key) pairs. Anchors without a
    stored vector cannot feed a centroid and are skipped, so a concept
    with no vectors gets no prototype.
    """
    groups: dict[Any, list[Sequence[float]]] = {}
    for concept, key in mentions:
        vector = vectors_by_id.get(key)
        if vector is not None:
            groups.setdefault(concept, []).append(vector)
    if not groups:
        return {}
    prototypes: dict[Any, list[float]] = {}
    for concept, group in groups.items():
        centroid = unit_rows(group).mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        prototypes[concept] = (centroid / norm if norm else centroid).tolist()
    return prototypes


def _first_mention_counts(anchors: Sequence[tuple[Any, Any, int]]) -> list[int]:
    """Concepts first seen per section, in section order.

    Each anchor is (concept, section, chunk position). A concept counts
    once, in the section where its earliest anchor sits; sections order
    by their own earliest anchor.
    """
    first_concept: dict[Any, tuple[int, Any]] = {}
    section_first: dict[Any, int] = {}
    for concept, section, position in anchors:
        if concept not in first_concept or position < first_concept[concept][0]:
            first_concept[concept] = (position, section)
        if section not in section_first or position < section_first[section]:
            section_first[section] = position
    ordered = sorted(section_first, key=lambda section: section_first[section])
    counts = dict.fromkeys(ordered, 0)
    for _position, section in first_concept.values():
        counts[section] += 1
    return [counts[section] for section in ordered]


async def _saturation_report(
    store: Any,
    tenant_id: str,
    document_id: str,
    coverage: Mapping[str, Any],
) -> dict[str, Any]:
    """Run the three probes over the stored index."""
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
    mentions = [
        (relation.target_id, relation.chunk_id)
        for relation in insight.relations
        if relation.relation_type == "MENTIONS" and relation.chunk_id is not None
    ]
    anchors = [
        (relation.target_id, relation.source_id, positions[relation.chunk_id])
        for relation in insight.relations
        if relation.relation_type == "MENTIONS" and relation.chunk_id in positions
    ]
    prototypes = _concept_prototypes(vectors_by_chunk, mentions)
    chunk_vectors = list(vectors_by_chunk.values())
    counts = _first_mention_counts(anchors)
    return {
        "chunks_with_vectors": len(chunk_vectors),
        "concepts_prototyped": len(prototypes),
        "sections_measured": len(counts),
        "int8_fidelity": int8_fidelity(chunk_vectors),
        "residual_bands": residual_bands(chunk_vectors, list(prototypes.values())),
        "saturation_curve": saturation_curve(counts),
        "first_mention_counts": counts,
        "coverage": dict(coverage),
    }


def main(argv: list[str] | None = None) -> int:
    """Ingest the book once (plan on) and run the probes; 0 = probes ran."""
    parser = argparse.ArgumentParser(
        description="Ingest one book with the plan on, then run the saturation probes."
    )
    parser.add_argument("--pdf", type=Path, required=True, help="The book to ingest.")
    parser.add_argument("--work-dir", type=Path, required=True, help="DuckDB file directory.")
    parser.add_argument("--parser", default="pypdf", help="The page parser (default pypdf).")
    parser.add_argument("--ollama-host", default=None, help="Override embedding.base_url.")
    parser.add_argument("--json", action="store_true", help="Print the JSON report.")
    args = parser.parse_args(argv)
    work_dir = args.work_dir.expanduser()
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / "saturation.duckdb"
    for stale in (db_path, work_dir / "saturation.duckdb.wal"):
        if stale.exists():
            stale.unlink()
    cfg = arm_config(True, db_path, args.parser, args.ollama_host)
    # The recorded baseline arm is the pooled embedder (per-chunk vectors,
    # 399,969 prompt tokens on this book). Pin the existing late_chunking
    # key off so the arm stays pooled whether or not the latechunk extra
    # is installed on this machine.
    cfg["embedding"] = {**(cfg.get("embedding") or {}), "late_chunking": False}
    ensure_ollama(cfg)

    from corpus_kb._setup.migrate import run_migrations
    from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store
    from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID
    from corpus_kb.tools.ingest_tools import ingest_file

    async def run() -> dict[str, Any]:
        await run_migrations(config_conn_str(cfg))
        store = await open_pool_typed_store(config_conn_str(cfg))
        try:
            result = await ingest_file(str(args.pdf.expanduser()), store, cfg)
            tenant = str(result.get("tenant_id") or DEFAULT_TENANT_ID)
            document_id = str(result.get("document_id"))
            coverage = result.get("coverage")
            if result.get("status") != "success" or not isinstance(coverage, dict):
                return {"ran": False, "result": result}
            report = await _saturation_report(store, tenant, document_id, coverage)
            return {
                "ran": True,
                "pdf": str(args.pdf),
                "status": result.get("status"),
                "embedding_mode": result.get("embedding_mode"),
                "report": report,
            }
        finally:
            await store.close()

    outcome = asyncio.run(run())
    if not outcome.get("ran"):
        print("the ingest did not complete; no probes ran", file=sys.stderr)
        print(json.dumps(outcome.get("result", {}), indent=2, sort_keys=True, ensure_ascii=False))
        return 1
    if args.json:
        print(json.dumps(outcome, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        inner = outcome["report"]
        print(f"chunks with vectors: {inner['chunks_with_vectors']}")
        print(f"concepts prototyped: {inner['concepts_prototyped']}")
        print(f"int8 fidelity: {inner['int8_fidelity']}")
        print(f"residual bands: {inner['residual_bands']}")
        print(f"saturation curve: {inner['saturation_curve']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
