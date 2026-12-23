"""The ``self_retrieval`` validator: every unit answers its own question.

A unit's question context comes from the metadata its strategy stamps:
the transcript strategy's ``qa_context.question`` or the survey
strategy's ``question``. Research-transcript units (``seq`` + ``speaker``
metadata) without a stamped question inherit the most recent
question-shaped unit before them, so an answer is checked against the
open exchange question.

The validator ranks units with a CHEAP lexical embedder: hashed token
counts, no model call, no network, no cache. That keeps the check usable
in the middle of an ingest. A question context is answered when one of
its own units outranks the best unit of every other context. A weaker
sibling is not failed: one exchange may answer through several units.

The mode rides the advisory channel, like ``transcript_meta``: findings
are data and it never raises. Units without a question context pass
untouched, so ``validate: off`` stays byte-identical.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Mapping, Sequence

from corpus_kb.utils.models import Chunk

from .document import IngestDocument
from .validate import Finding

#: Width of the cheap embedding. Fixed so vectors stay comparable across
#: calls; 1024 keeps token collisions rare on transcript-sized units.
LEXICAL_DIMENSIONS = 1024

#: Any embedder method fits: one text in, one numeric vector out.
EmbedFn = Callable[[str], Sequence[float]]

_TOKEN = re.compile(r"\w+")


def lexical_embed(text: str) -> list[float]:
    """Cheap deterministic embedding: hashed token counts, L2-normalized.

    Each token lands in one bucket with a hash-derived sign, so colliding
    tokens cancel in expectation instead of always inflating similarity.
    ``blake2b`` keeps the buckets stable across processes (unlike
    ``hash()``). No model, no network, no cache: safe mid-ingest.
    """
    vector = [0.0] * LEXICAL_DIMENSIONS
    for token in _TOKEN.findall(text.lower()):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "big") % LEXICAL_DIMENSIONS
        vector[bucket] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity; 0.0 for mismatched widths or a zero vector."""
    if len(a) != len(b):
        return 0.0
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)


def _stamped_question(chunk: Chunk) -> str | None:
    """The question a strategy stamped into the chunk metadata, if any."""
    qa_context = chunk.metadata.get("qa_context")
    if isinstance(qa_context, Mapping):
        question = qa_context.get("question")
        if isinstance(question, str) and question.strip():
            return question.strip()
    question = chunk.metadata.get("question")
    if isinstance(question, str) and question.strip():
        return question.strip()
    return None


def _is_research_unit(chunk: Chunk) -> bool:
    """Research-transcript units carry their turn position and speaker."""
    return "seq" in chunk.metadata and "speaker" in chunk.metadata


def question_contexts(doc: IngestDocument) -> dict[int, str]:
    """Question context per unit index: metadata first, document order next.

    A stamped question always wins. A question-shaped unit opens a new
    context and never inherits one. A research unit after an open question
    inherits it (the exchange question). Other units stay context-free.
    """
    contexts: dict[int, str] = {}
    open_question = ""
    for index, chunk in enumerate(doc.chunks):
        stamped = _stamped_question(chunk)
        if stamped is not None:
            contexts[index] = stamped
            open_question = stamped
            continue
        if "?" in chunk.text:
            open_question = chunk.text.strip()
            continue
        if open_question and _is_research_unit(chunk):
            contexts[index] = open_question
    return contexts


def self_retrieval_findings(
    doc: IngestDocument,
    embed: EmbedFn = lexical_embed,
) -> list[Finding]:
    """Units whose question context retrieves another context's unit first.

    ``embed`` is the cheap path by default; callers holding vectors may
    pass any sync embedder method. Never raises: a failing embedder is one
    advisory finding, because the mode contract is findings, not errors.
    """
    try:
        return _findings(doc, embed)
    except Exception as exc:  # the mode contract is findings, never raises
        return [
            Finding(
                validator="self_retrieval",
                code="validator-error",
                severity="warning",
                detail=f"self-retrieval skipped: {type(exc).__name__}",
            )
        ]


def _findings(doc: IngestDocument, embed: EmbedFn) -> list[Finding]:
    contexts = question_contexts(doc)
    if not contexts:
        return []
    vectors = {index: embed(doc.chunks[index].text) for index in contexts}
    queries: dict[str, Sequence[float]] = {}
    findings: list[Finding] = []
    for question in dict.fromkeys(contexts.values()):
        if question not in queries:
            queries[question] = embed(question)
        query = queries[question]
        scores = {index: _cosine(query, vector) for index, vector in vectors.items()}
        own = [index for index, context in contexts.items() if context == question]
        own_best = max(scores[index] for index in own)
        winner = max(scores, key=lambda index: (scores[index], -index))
        if scores[winner] <= own_best:
            continue
        weakest = min(own, key=lambda index: (scores[index], index))
        findings.append(
            Finding(
                validator="self_retrieval",
                code="question-not-retrieved",
                severity="warning",
                detail=(
                    f"question context of chunk {doc.chunks[weakest].chunk_id} retrieves "
                    f"chunk {doc.chunks[winner].chunk_id} first"
                ),
                chunk_id=str(doc.chunks[weakest].chunk_id),
            )
        )
    findings.sort(key=lambda finding: (finding.code, finding.chunk_id or "", finding.detail))
    return findings
