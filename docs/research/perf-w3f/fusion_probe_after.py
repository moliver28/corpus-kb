"""W3-f AFTER-probe: the shipped fusion path (retrieval._rrf, in-process).

Times the real `_rrf` (the W3-f implementation, imported from the branch
worktree) over the same per-query 3-fusion chain and fixtures as the BASE
probe (fusion_probe.py): production 150+150 arms at 50 percent overlap,
tie-heavy, disjoint, and one-empty-leg shapes, rrf_k 60. Output JSON goes
to docs/research/perf-w3f/fusion-probe-after-run<N>.json.

Byte identity against the live SQL fusion is re-asserted here too: the
same rows must come back repr-identical from corpus.rrf_fusion (driven
inline, read-only) and from the shipped _rrf.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import struct
import sys
import time
from typing import Any
from uuid import UUID, uuid5

sys.path.insert(0, "F:/Documents/ZCode/.zcode/.zcode/worktrees/w3f/Corpus-kb/src")

from corpus_kb.research.retrieval import _rrf  # noqa: E402

DSN = "postgresql://postgres:postgres@localhost:5432/corpus_kb"
DEPTH = 150
RRF_K = 60
RRF_NAMESPACE = "6f6f6f6f-6f6f-6f6f-6f6f-6f6f6f6f6f6f"

_SQL_FUSION = (
    "SELECT chunk_id, text, source, doc_id, score "
    "FROM corpus.rrf_fusion($1::jsonb, $2::jsonb, $3, $4)"
)

_WORDS = (
    "housing policy unit exchange answer question speaker role window parent "
    "budget transcript meeting council district permit zoning appeal score "
    "tenant landlord lease eviction shelter ordinance amendment quorum vote"
).split()


def _text(seed: int, n: int = 48) -> str:
    return " ".join(_WORDS[(seed * 7 + i * 13) % len(_WORDS)] for i in range(n))


def _cid(grain: str, i: int) -> str:
    return str(uuid5(UUID(RRF_NAMESPACE), f"corpus-research:{grain}:{i}"))


def _arm_row(grain: str, i: int, score: float, kind: str) -> dict[str, Any]:
    rid = i + 1
    return {
        "chunk_id": _cid(grain, i),
        "text": _text(i),
        "source": "",
        "doc_id": _cid("doc", i // 4),
        "score": score,
        "_key": f"{grain}:{rid}",
        "_kind": kind,
        "_unit_id": rid if grain == "unit" else None,
        "_exchange_id": rid if grain == "exchange" else None,
        "_seq": i,
        "_doc_id": _cid("doc", i // 4),
    }


def _fixture(overlap: float, tie: bool, empty_lexical: bool = False):
    dense = [
        _arm_row("unit", i, 0.9 if tie else (1.0 - i / 1000.0), "answer")
        for i in range(DEPTH)
    ]
    if empty_lexical:
        return dense, []
    n = int(DEPTH * overlap)
    lexical = [
        _arm_row("unit", i, 0.5 if tie else (0.8 - i / 900.0), "question")
        for i in range(DEPTH - n, DEPTH + n)
    ]
    return dense, lexical


async def p_sql(conn, dense, lexical, depth, rrf_k):
    """The OLD path, inline: SQL fusion + whitelist re-attach (for identity)."""
    if not dense and not lexical:
        return []
    rows = await conn.fetch(_SQL_FUSION, json.dumps(dense), json.dumps(lexical), depth, rrf_k)
    by_uuid = {str(row["chunk_id"]): row for row in dense + lexical}
    fused = []
    for row in rows:
        item = {
            "chunk_id": str(row["chunk_id"]),
            "text": row["text"],
            "source": "",
            "doc_id": str(row["doc_id"]),
            "score": float(row["score"]),
        }
        meta = by_uuid.get(str(row["chunk_id"]))
        if meta is not None:
            for name in ("_key", "_kind", "_unit_id", "_exchange_id", "_seq", "_doc_id"):
                if name in meta:
                    item[name] = meta[name]
        fused.append(item)
    fused.sort(key=lambda item: (-float(item["score"]), str(item["chunk_id"])))
    return fused


async def main() -> int:
    import asyncpg

    conn = await asyncpg.connect(DSN)

    fixtures = {
        "prod_50pct": (_fixture(0.5, False), _fixture(0.5, False)),
        "tie_heavy": (_fixture(0.9, True), _fixture(0.9, True)),
        "disjoint": (_fixture(0.0, False), _fixture(0.0, False)),
        "empty_lex": (_fixture(1.0, False, True), _fixture(0.5, False)),
    }

    for name, (f1, f2) in fixtures.items():
        u = _rrf(*f1, DEPTH, RRF_K)
        e = _rrf(*f2, DEPTH, RRF_K)
        shipped = _rrf(u, e, DEPTH, RRF_K)
        b1 = await p_sql(conn, *f1, DEPTH, RRF_K)
        b2 = await p_sql(conn, *f2, DEPTH, RRF_K)
        sqlu = await p_sql(conn, b1, b2, DEPTH, RRF_K)
        assert repr(shipped) == repr(sqlu), f"{name}: shipped _rrf diverged from SQL fusion"
        for rb, rp in zip(sqlu, shipped):
            assert struct.pack("d", rb["score"]) == struct.pack("d", rp["score"])
        print(f"identity {name}: OK ({len(shipped)} rows)")

    runs = []
    for run_no in range(3):
        per_fixture: dict[str, float] = {}
        for name, fx in fixtures.items():
            for _ in range(20):
                _rrf(*fx[0], DEPTH, RRF_K)
            deltas = []
            for _ in range(200):
                t0 = time.perf_counter()
                u = _rrf(*fx[0], DEPTH, RRF_K)
                e = _rrf(*fx[1], DEPTH, RRF_K)
                _rrf(u, e, DEPTH, RRF_K)
                deltas.append((time.perf_counter() - t0) * 1000.0)
            per_fixture[name] = round(statistics.median(deltas), 4)
        runs.append({"run": run_no + 1, "chain_p50_ms_by_fixture": per_fixture})
        print(json.dumps(runs[-1]))

    await conn.close()
    summary = {
        name: round(statistics.median([r["chain_p50_ms_by_fixture"][name] for r in runs]), 4)
        for name in fixtures
    }
    out = {"summary": summary, "runs": runs}
    print("SUMMARY " + json.dumps(summary))
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
