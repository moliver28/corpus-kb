"""The in-tree MinHash + LSH core behind the lexical read pair.

Pure deterministic helpers (stdlib only): word shingling, the keyed hash
permutations, LSH banding for duplicate candidates, and the shared rank
key. :mod:`corpus_kb.tools.lexical_similar_tools` keeps the public
signature/similarity functions and the async read ops with their
envelopes.
"""

from __future__ import annotations

import hashlib
from itertools import pairwise

SIGNATURE_LENGTH = 64
BAND_ROWS = 4

Row = dict[str, object]


def _shingles(text: str) -> list[str]:
    """Lowercased word bigrams; a one-word chunk falls back to unigrams."""
    words = text.lower().split()
    if len(words) < 2:
        return words
    return [f"{first} {second}" for first, second in pairwise(words)]


def _hash(row: int, shingle: str) -> int:
    """One fixed permutation: keyed BLAKE2b, 8 bytes, big-endian."""
    payload = f"mh|{row}|{shingle}".encode()
    return int.from_bytes(hashlib.blake2b(payload, digest_size=8).digest(), "big")


def _rank_key(row: Row) -> tuple[float, str]:
    """Jaccard descending, then chunk_id ascending (the pinned tiebreak)."""
    raw = row.get("score")
    score = float(raw) if isinstance(raw, (int, float)) else 0.0
    return (-score, str(row.get("chunk_id", "")))


def _candidate_pairs(
    signatures: dict[str, tuple[int, ...]],
) -> list[tuple[str, str]]:
    """Deterministic LSH candidate pairs over MinHash band buckets."""
    bands = SIGNATURE_LENGTH // BAND_ROWS
    buckets: dict[tuple[int, bytes], list[str]] = {}
    for chunk_id_value in sorted(signatures):
        sig = signatures[chunk_id_value]
        if not sig:
            continue
        for band in range(bands):
            window = sig[band * BAND_ROWS : (band + 1) * BAND_ROWS]
            key = (band, _band_key(",".join(map(str, window))))
            buckets.setdefault(key, []).append(chunk_id_value)
    pairs: set[tuple[str, str]] = set()
    for members in buckets.values():
        if len(members) < 2:
            continue
        for index, first in enumerate(members):
            for second in members[index + 1 :]:
                pairs.add((min(first, second), max(first, second)))
    return sorted(pairs)


def _band_key(value: str) -> bytes:
    """One stable band-bucket key (same keyed rule as the signatures)."""
    return hashlib.blake2b(value.encode("utf-8"), digest_size=16).digest()
