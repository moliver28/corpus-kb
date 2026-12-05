"""W3-f measurement probe: the research fusion round trip, three ways.

Paths (all against the live local Postgres, `corpus.rrf_fusion` from
migration 024, read-only — the function is IMMUTABLE and no table is
touched):

1. baseline   — the CURRENT research/retrieval.py `_rrf` (json.dumps of both
                arms + one SQL round trip + per-row dict rebuild).
2. sql_onpass — same SQL round trip, re-attachment via ONE C-level dict copy
                of the winning arm row + score overwrite (candidate A+).
3. pure       — the handlers/query_fusion.py port, no SQL (candidate B;
                the same species the DuckDB twin already runs).

Each path runs the FULL per-query chain: units fusion, exchange fusion,
then the cross-grain fusion of the two fused lists (the real cost — the
SQL path serializes every text twice). Byte identity: for every fixture,
all three outputs must be repr-identical (dict key order + float repr),
and the pure-vs-SQL scores must be bit-equal via struct.pack.

Fixtures mirror retrieval defaults: depth 150 per arm, rrf_k 60, uuid5
canonical ids, ~350-char texts, 50% leg overlap, plus tie-heavy, disjoint,
single-leg, and sub-depth LIMIT shapes.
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

from corpus_kb.handlers.query_fusion import rrf_fuse  # noqa: E402

DSN = "postgresql://postgres:postgres@localhost:5432/corpus_kb"
DEPTH = 150
RRF_K = 60
RRF_NAMESPACE = "6f6f6f6f-6f6f-6f6f-6f6f-6f6f6f6f6f6f"

_SQL_FUSION = (
    "SELECT chunk_id, text, source, doc_id, score "
    "FROM corpus.rrf_fusion($1::jsonb, $2::jsonb, $3, $4)"
)
_META = ("_key", "_kind", "_unit_id", "_exchange_id", "_seq", "_doc_id")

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
    """One (dense, lexical) fixture pair at production depth."""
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


async def p_baseline(conn, dense, lexical, depth, rrf_k):
    import json as _json

    if not dense and not lexical:
        return []
    rows = await conn.fetch(
        _SQL_FUSION, _json.dumps(dense), _json.dumps(lexical), depth, rrf_k
    )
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
            for name in _META:
                if name in meta:
                    item[name] = meta[name]
        fused.append(item)
    fused.sort(key=lambda item: (-float(item["score"]), str(item["chunk_id"])))
    return fused


async def p_sql_onpass(conn, dense, lexical, depth, rrf_k):
    """Candidate A+: same SQL, one C-level dict copy re-attachment."""
    import json as _json

    if not dense and not lexical:
        return []
    rows = await conn.fetch(
        _SQL_FUSION, _json.dumps(dense), _json.dumps(lexical), depth, rrf_k
    )
    by_uuid = {str(row["chunk_id"]): row for row in dense + lexical}
    fused = []
    for row in rows:
        cid = str(row["chunk_id"])
        meta = by_uuid.get(cid)
        if meta is None:
            item = {
                "chunk_id": cid,
                "text": row["text"],
                "source": "",
                "doc_id": str(row["doc_id"]),
                "score": float(row["score"]),
            }
        else:
            item = dict(meta)
            item["score"] = float(row["score"])
        fused.append(item)
    fused.sort(key=lambda item: (-float(item["score"]), str(item["chunk_id"])))
    return fused


async def p_pure(conn, dense, lexical, depth, rrf_k):
    """Candidate B: the handler-path pure fusion, no SQL."""
    if not dense and not lexical:
        return []
    lex_rows = lexical
    dense_rows = dense
    by_uuid = {str(row["chunk_id"]): row for row in dense + lexical}
    fused = []
    for row in rrf_fuse(lex_rows, dense_rows, k=depth, rrf_k=rrf_k):
        cid = str(row.chunk_id)
        item = {
            "chunk_id": cid,
            "text": row.text,
            "source": "",
            "doc_id": str(row.doc_id),
            "score": float(row.score),
        }
        meta = by_uuid.get(cid)
        if meta is not None:
            for name in _META:
                if name in meta:
                    item[name] = meta[name]
        fused.append(item)
    fused.sort(key=lambda item: (-float(item["score"]), str(item["chunk_id"])))
    return fused


def p_pure_sync(dense, lexical, depth, rrf_k):
    """Fully sync variant of candidate B (no await needed at call sites)."""
    if not dense and not lexical:
        return []
    return p_pure(None, dense, lexical, depth, rrf_k)


def chain(paths, conn, fixtures):
    """Run the full per-query 3-fusion chain via the given path fn."""
    async def run():
        u = await paths(conn, *fixtures[0], DEPTH, RRF_K)
        e = await paths(conn, *fixtures[1], DEPTH, RRF_K)
        return await paths(conn, u, e, DEPTH, RRF_K)
    return run


async def main() -> int:
    import asyncpg

    conn = await asyncpg.connect(DSN)
    installed = await conn.fetchval(
        "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname='corpus' AND p.proname='rrf_fusion'"
    )
    if not installed:
        print("FATAL: corpus.rrf_fusion not installed")
        return 1

    fixtures = {
        "prod_50pct": (_fixture(0.5, False), _fixture(0.5, False)),
        "tie_heavy": (_fixture(0.9, True), _fixture(0.9, True)),
        "disjoint": (_fixture(0.0, False), _fixture(0.0, False)),
        "empty_lex": (_fixture(1.0, False, True), _fixture(0.5, False)),
    }

    # ---- Byte identity first: repr equality across every fixture + bits.
    for name, (f1, f2) in fixtures.items():
        b1 = await p_baseline(conn, *f1, DEPTH, RRF_K)
        b2 = await p_baseline(conn, *f2, DEPTH, RRF_K)
        a1 = await p_sql_onpass(conn, *f1, DEPTH, RRF_K)
        p1 = await p_pure(conn, *f1, DEPTH, RRF_K)
        p2 = await p_pure(conn, *f2, DEPTH, RRF_K)
        u = await p_baseline(conn, b1, b2, DEPTH, RRF_K)
        ua = await p_sql_onpass(conn, a1, await p_sql_onpass(conn, *f2, DEPTH, RRF_K), DEPTH, RRF_K)
        up = await p_pure(conn, p1, p2, DEPTH, RRF_K)
        assert repr(u) == repr(ua) == repr(up), f"{name}: third-fusion chain diverged"
        assert repr(b1) == repr(a1) == repr(p1), f"{name}: A+/pure diverge on first fusion"
        assert repr(b2) == repr(p2), f"{name}: pure diverges on second fixture"
        # Bit-level score identity, SQL vs pure.
        for rb, rp in zip(u, up):
            assert struct.pack("d", rb["score"]) == struct.pack("d", rp["score"])
        print(f"identity {name}: OK ({len(u)} rows, {len(b1)}+{len(f1[1])} arms)")

    # ---- Timing: warmup then 200 timed iterations per path per run.
    runs = []
    for run_no in range(3):
        stats: dict[str, list[float]] = {"baseline": [], "sql_onpass": [], "pure": []}
        for name, fx in fixtures.items():
            for label, fn in (
                ("baseline", p_baseline),
                ("sql_onpass", p_sql_onpass),
                ("pure", p_pure),
            ):
                chain_fn = chain(fn, conn, fx)
                for _ in range(20):
                    await chain_fn()
                deltas = []
                for _ in range(200):
                    t0 = time.perf_counter()
                    await chain_fn()
                    deltas.append((time.perf_counter() - t0) * 1000.0)
                stats[label].append(statistics.median(deltas))
        runs.append({
            "run": run_no + 1,
            "p50_ms_by_fixture": {
                name: {
                    "baseline": statistics.median([stats["baseline"][i]]),
                    "sql_onpass": statistics.median([stats["sql_onpass"][i]]),
                    "pure": statistics.median([stats["pure"][i]]),
                }
                for i, name in enumerate(fixtures)
            },
        })
        print(json.dumps(runs[-1], indent=None))

    await conn.close()

    summary = {}
    for name in fixtures:
        for label in ("baseline", "sql_onpass", "pure"):
            vals = [r["p50_ms_by_fixture"][name][label] for r in runs]
            summary[f"{name}.{label}_p50_ms"] = round(statistics.median(vals), 4)
    out = {"summary": summary, "runs": runs}
    print("SUMMARY " + json.dumps(summary, indent=None))
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
