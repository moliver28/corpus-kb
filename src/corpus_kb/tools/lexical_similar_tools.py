"""The lexical read pair: word-overlap similar + duplicates (degraded G1).

One handler per operation, shared by every surface — the
``tools/search_tools.py`` pattern. Both ops rank stored chunk TEXT with
an in-tree MinHash (no vectors, no Ollama): the vector store can be
fully degraded and both ops still answer; the scoring runs in a worker
thread, so the event loop never blocks. Deterministic outputs
(zero-drift rule 9): the MinHash permutations are fixed (keyed BLAKE2b),
the rank is Jaccard descending with a chunk_id ascending tiebreak, and
rows are ``{chunk_id, score, source}`` with ``k`` defaulting to 10.

Both ops return ONE declared key-set
(``{status, result, reason, remedy, window_truncated}``): reason and
remedy are ``None`` on success, and ``window_truncated`` is True when
the corpus has more rows than the working-set window, so the ranking
saw a prefix only. Honest outcomes: a ``lexical_similar`` seed chunk
that is absent from the corpus returns the abstain envelope (status
``unavailable``, reason + remedy named) — never an empty success; a
seed the window cut off names the window instead of the corpus.
``lexical_duplicates`` answers an empty corpus with the empty success
it is (nothing duplicated).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.tools._uuid_input import uuid_arg
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID
from corpus_kb.tools.lexical_minhash import (
    SIGNATURE_LENGTH,
    Row,
    _candidate_pairs,
    _hash,
    _rank_key,
    _shingles,
)

__all__ = [
    "LEXICAL_SEED_REASON",
    "LEXICAL_SEED_REMEDY",
    "LEXICAL_WINDOW_REASON",
    "LEXICAL_WINDOW_REMEDY",
    "lexical_duplicates",
    "lexical_similar",
]

# The honest abstain envelope's strings (same vocabulary as
# search_similar's seed-vector abstain).
LEXICAL_SEED_REASON = "the seed chunk was not found in the corpus"
LEXICAL_SEED_REMEDY = "Ingest the document that holds this chunk, then run it again."
# The window-miss abstain: the seed exists, but the bounded working set
# (chunk_id ascending) cut it before the scan saw it.
LEXICAL_WINDOW_REASON = "the seed chunk is outside the working-set window"
LEXICAL_WINDOW_REMEDY = (
    "The corpus is larger than the chunk window; narrow the corpus, then run it again."
)

# The working-set bound (the lexical_classify window convention).
MAX_CHUNK_WINDOW = 50_000

# MinHash parameters: fixed, in-tree, stdlib only.
_ROUND = 6

_UNAVAILABLE = "unavailable"


def signature(text: str) -> tuple[int, ...]:
    """The chunk's MinHash signature; text with no words has none."""
    shingles = _shingles(text)
    if not shingles:
        return ()
    return tuple(
        min(_hash(row, shingle) for shingle in shingles) for row in range(SIGNATURE_LENGTH)
    )


def similarity(first: tuple[int, ...], second: tuple[int, ...]) -> float:
    """The MinHash Jaccard estimate: signature agreement over rows."""
    if not first or not second:
        return 0.0
    agree = sum(1 for a, b in zip(first, second, strict=True) if a == b)
    return agree / len(first)


def _abstain(
    truncated: bool,
    *,
    reason: str = LEXICAL_SEED_REASON,
    remedy: str = LEXICAL_SEED_REMEDY,
) -> dict[str, object]:
    """The honest no-op envelope: one key-set, reason + remedy named."""
    return {
        "status": _UNAVAILABLE,
        "result": [],
        "reason": reason,
        "remedy": remedy,
        "window_truncated": truncated,
    }


def _success(result: list[Row], truncated: bool) -> dict[str, object]:
    """The success envelope: reason and remedy stay declared but null."""
    return {
        "status": "success",
        "result": result,
        "reason": None,
        "remedy": None,
        "window_truncated": truncated,
    }


def _rank_similar(seed_text: str, texts: dict[str, str], sources: dict[str, str]) -> list[Row]:
    """Score every chunk against the seed. CPU-bound: run in a thread."""
    seed_signature = signature(seed_text)
    ranked: list[Row] = []
    for chunk_id_value, text in texts.items():
        score = similarity(seed_signature, signature(text))
        if score <= 0.0:
            continue
        ranked.append(
            {
                "chunk_id": chunk_id_value,
                "score": round(score, _ROUND),
                "source": sources[chunk_id_value],
            }
        )
    ranked.sort(key=_rank_key)
    return ranked


def _rank_duplicates(texts: dict[str, str], sources: dict[str, str]) -> list[Row]:
    """Sign each chunk, score LSH pairs, keep best overlaps. Run in a thread."""
    signatures = {chunk_id_value: signature(text) for chunk_id_value, text in texts.items()}
    best: dict[str, float] = {}
    for first, second in _candidate_pairs(signatures):
        score = similarity(signatures[first], signatures[second])
        best[first] = max(best.get(first, 0.0), score)
        best[second] = max(best.get(second, 0.0), score)
    ranked = [
        {
            "chunk_id": chunk_id_value,
            "score": round(score, _ROUND),
            "source": sources[chunk_id_value],
        }
        for chunk_id_value, score in best.items()
        if score > 0.0
    ]
    ranked.sort(key=_rank_key)
    return ranked


async def lexical_similar(
    pg_pool: asyncpg.Pool,
    chunk_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int = 10,
) -> dict[str, object]:
    """Rank chunks by word overlap with one stored chunk (no vectors).

    Deterministic: Jaccard descending, chunk_id ascending on ties. Rows
    carry ``{chunk_id, score, source}``; a seed chunk absent from the
    corpus gets the honest abstain envelope, not an empty success, and
    one the window cut off gets the window abstain. ``window_truncated``
    is True when the corpus has more rows than the working-set window
    (MAX_CHUNK_WINDOW), so the ranking saw a prefix only.
    """
    from corpus_kb.handlers.query_lexical_reads import chunk_exists, chunk_text_rows

    tenant = str(uuid_arg(tenant_id, "tenant_id"))
    rows = await chunk_text_rows(pg_pool, tenant_id=tenant, limit=MAX_CHUNK_WINDOW + 1)
    truncated = len(rows) > MAX_CHUNK_WINDOW
    rows = rows[:MAX_CHUNK_WINDOW]
    texts: dict[str, str] = {}
    sources: dict[str, str] = {}
    for row in rows:
        chunk_id_value = str(row["chunk_id"])
        texts[chunk_id_value] = str(row.get("text", ""))
        sources[chunk_id_value] = str(row.get("source", ""))
    seed_id = str(uuid_arg(chunk_id, "chunk_id"))
    seed_text = texts.pop(seed_id, None)
    if seed_text is None:
        # A cut window can hide a seed that exists: ask chunks directly so
        # the abstain reason stays factual.
        if truncated and await chunk_exists(pg_pool, tenant_id=tenant, chunk_id=seed_id):
            return _abstain(truncated, reason=LEXICAL_WINDOW_REASON, remedy=LEXICAL_WINDOW_REMEDY)
        return _abstain(truncated)
    ranked = await asyncio.to_thread(_rank_similar, seed_text, texts, sources)
    return _success(ranked[:k], truncated)


async def lexical_duplicates(
    pg_pool: asyncpg.Pool,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int = 10,
) -> dict[str, object]:
    """Rank chunks by their best word overlap with another chunk.

    Candidate pairs come from MinHash LSH banding (deterministic), and
    each row keeps one chunk's best overlap score. An empty corpus is
    the empty success it is. ``window_truncated`` is True when the
    corpus has more rows than the working-set window, so the scan saw
    a prefix.
    """
    from corpus_kb.handlers.query_lexical_reads import chunk_text_rows

    rows = await chunk_text_rows(
        pg_pool, tenant_id=str(uuid_arg(tenant_id, "tenant_id")), limit=MAX_CHUNK_WINDOW + 1
    )
    truncated = len(rows) > MAX_CHUNK_WINDOW
    rows = rows[:MAX_CHUNK_WINDOW]
    texts: dict[str, str] = {}
    sources: dict[str, str] = {}
    for row in rows:
        chunk_id_value = str(row["chunk_id"])
        texts[chunk_id_value] = str(row.get("text", ""))
        sources[chunk_id_value] = str(row.get("source", ""))
    ranked = await asyncio.to_thread(_rank_duplicates, texts, sources)
    return _success(ranked[:k], truncated)
