"""Per-method phrase centroids for the question router (wave 2).

The router module owns the decision; this module owns the vector math:
the phrase-material fingerprint, the per-register centroid cache, and
the small deterministic helpers (mean, unit-norm, cosine). Kept separate
so the decision logic stays under the 250-line soft limit. This module
also owns the ``RoutingEmbedder`` protocol the router and this module
share, so the import between them stays one-way (CodeQL triage).

The cache key binds the register version AND the phrase material AND the
vector width AND the embedder model name, so a version bump, an edited
register, or another embedder can never reuse stale centroids. Entries
are computed on demand, one method at a time.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from corpus_kb.analysis.method_register import MethodRegister


class RoutingEmbedder(Protocol):
    """The one embedder call this router makes (the query-router call)."""

    def embed(self, text: str) -> list[float]:
        """Return one embedding vector for the text."""
        ...


_CENTROID_CACHE: dict[tuple[str, str, int, str], dict[str, list[float]]] = {}


def phrase_fingerprint(register: MethodRegister) -> str:
    """A stable digest of the phrase material behind the centroids."""
    parts: list[str] = []
    for record in register.methods:
        joined = "\x1e".join(sorted(record.question_phrases or []))
        parts.append(f"{record.id}\x1f{joined}")
    return hashlib.sha256("\x1d".join(parts).encode("utf-8")).hexdigest()


def centroids_for(
    register: MethodRegister,
    embedder: RoutingEmbedder,
    dims: int,
    wanted: list[str],
) -> dict[str, list[float]]:
    """Per-method phrase centroids for the wanted methods, cached.

    The centroid is the L2-normalized mean of the row's phrase vectors.
    Phrase vectors of a foreign width are skipped, so a misbehaving
    embedder degrades to a zero centroid instead of crashing.
    """
    key = (
        register.register_version,
        phrase_fingerprint(register),
        dims,
        str(getattr(embedder, "model", "")),
    )
    cache = _CENTROID_CACHE.setdefault(key, {})
    wanted_set = set(wanted)
    for record in register.methods:
        if record.id not in wanted_set or record.id in cache:
            continue
        phrases = record.question_phrases or []
        vectors = [vector for vector in map(embedder.embed, phrases) if len(vector) == dims]
        cache[record.id] = normalized(mean(vectors)) if vectors else [0.0] * dims
    return cache


def mean(vectors: list[list[float]]) -> list[float]:
    """The coordinate-wise mean. Same input order, same float, always."""
    count = len(vectors)
    dim = len(vectors[0])
    return [sum(vector[index] for vector in vectors) / count for index in range(dim)]


def normalized(vector: list[float]) -> list[float]:
    """Scale to unit length; a zero vector stays zero."""
    norm = sum(value * value for value in vector) ** 0.5
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


def usable_vector(vector: list[float]) -> list[float] | None:
    """The question vector, or ``None`` when it is empty or all zero.

    A zero-vector embedding is the degraded-embedder signal; it never
    fakes confidence.
    """
    if vector and not all(value == 0.0 for value in vector):
        return vector
    return None


def normalize_text(text: str) -> str:
    """Casefold and collapse whitespace runs to single spaces."""
    return " ".join(text.split()).casefold()


def phrase_document_frequencies(register: MethodRegister) -> dict[str, int]:
    """Per-phrase document frequency over the register's phrase material.

    df counts the rows whose normalized ``question_phrases`` carry the
    normalized phrase text; one row is one document. A phrase only one
    row authors is maximally specific (df 1); a phrase every row shares
    cannot tell rows apart (df N).
    """
    df: dict[str, int] = {}
    for record in register.methods:
        for phrase in record.question_phrases or []:
            text = normalize_text(phrase)
            df[text] = df.get(text, 0) + 1
    return df


def idf_weights(register: MethodRegister) -> dict[str, float]:
    """Normalized idf per phrase text: ``ln(N/df)/ln(N)``, unique = 1.0.

    ``N`` is the row count that carries phrases. A phrase every row
    shares scores 0.0: it carries no routing signal. ``N <= 1`` answers
    1.0 for every phrase (the log ratio is undefined; a lone row's
    phrase is the strongest evidence there is).
    """
    df = phrase_document_frequencies(register)
    n = sum(1 for record in register.methods if record.question_phrases)
    if n <= 1:
        return dict.fromkeys(df, 1.0)
    log_n = math.log(n)
    return {text: math.log(n / df[text]) / log_n for text in df}


@dataclass(frozen=True)
class PhraseIndex:
    """Precomputed normalized phrases, counts, names, and IDF weights.

    Built once per cached register version and shared read-only across calls.
    """

    entries: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]
    phrase_counts: Mapping[str, int]
    names: Mapping[str, str]
    idf_weights: Mapping[str, float]


def build_phrase_index(register: MethodRegister) -> PhraseIndex:
    """Precompute normalized phrases, counts, names, and IDF weights once."""
    entries: list[tuple[str, str, tuple[tuple[str, str], ...]]] = []
    phrase_counts: dict[str, int] = {}
    names: dict[str, str] = {}
    df: dict[str, int] = {}
    for record in register.methods:
        phrases = record.question_phrases
        if not phrases:
            continue
        pairs = tuple((phrase, normalize_text(phrase)) for phrase in phrases)
        entries.append((record.id, record.name, pairs))
        phrase_counts[record.id] = len(phrases)
        names[record.id] = record.name
        for _, text in pairs:
            df[text] = df.get(text, 0) + 1
    n = len(entries)
    if n <= 1:
        weights: dict[str, float] = dict.fromkeys(df, 1.0)
    else:
        log_n = math.log(n)
        weights = {text: math.log(n / count) / log_n for text, count in df.items()}
    return PhraseIndex(
        entries=tuple(entries),
        phrase_counts=MappingProxyType(phrase_counts),
        names=MappingProxyType(names),
        idf_weights=MappingProxyType(weights),
    )


def phrase_scores(
    candidate_ids: list[str],
    hits: dict[str, list[str]],
    register: MethodRegister,
    *,
    weights: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """IDF-weighted phrase evidence per row: the sum of normalized idf
    over the row's matched phrases.

    The former phrase-hit share (hits / authored count) punished rows
    for rich phrase material: a question that is one seeded phrase
    capped at ``1/phrase_count`` (issue #447). The information-retrieval
    standard weights each matched phrase by its register-wide
    specificity instead: a phrase only this row authors is full
    evidence (1.0); a phrase shared by k rows scores ``ln(N/k)/ln(N)``
    and helps only to tell those rows apart. More matched phrases add
    evidence (Lucene phrase-query scoring sums term idf), and the
    margin rule separates rows on the evidence only one row holds.
    """
    resolved = idf_weights(register) if weights is None else weights
    return {
        method_id: sum(resolved[normalize_text(p)] for p in hits.get(method_id, []))
        for method_id in candidate_ids
    }


def cosine(question_vector: list[float], centroid: list[float]) -> float:
    """Cosine of two unit vectors: their plain dot product."""
    return sum(left * right for left, right in zip(question_vector, centroid, strict=True))
