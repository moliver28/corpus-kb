"""The degraded ask path's extractive answer (design v3.1, decision D2).

When generation is dead (status ``degraded``), the ask operation stops
returning an empty answer. It composes one deterministic extractive
answer from the retrieved evidence: the top 3 evidence blocks, the 2
lead sentences of each. The rank is score descending with a chunk_id
ascending tiebreak, so harnesses can snapshot the output (zero-drift
rule 9). Pure composition only: no retrieval, no LLM call.
"""

from __future__ import annotations

# The answer_mode vocabulary (design §W3): emitted under ``result`` only
# on the degraded path, so success/empty payloads stay byte-identical.
ANSWER_MODE_EXTRACTIVE = "extractive"
ANSWER_MODE_GENERATED = "generated"
ANSWER_MODE_NONE = "none"

# The pinned extractive shape: top 3 blocks, 2 lead sentences each.
EXTRACTIVE_BLOCK_COUNT = 3
EXTRACTIVE_SENTENCES_PER_BLOCK = 2

__all__ = [
    "ANSWER_MODE_EXTRACTIVE",
    "ANSWER_MODE_GENERATED",
    "ANSWER_MODE_NONE",
    "EXTRACTIVE_BLOCK_COUNT",
    "EXTRACTIVE_SENTENCES_PER_BLOCK",
    "extractive_answer",
]


def extractive_answer(sources: list[dict[str, object]]) -> str:
    """Join the lead sentences of the top-ranked evidence blocks.

    The rank is score descending, chunk_id ascending on ties. Each block
    contributes its first non-empty sentences; blocks with no usable
    text contribute nothing. Blocks join with one blank line so a
    paragraph boundary marks every evidence block.
    """
    ranked = sorted(sources, key=_rank_key)
    paragraphs: list[str] = []
    for source in ranked[:EXTRACTIVE_BLOCK_COUNT]:
        lead = _lead_sentences(str(source.get("text", "")))
        if lead:
            paragraphs.append(" ".join(lead))
    return "\n\n".join(paragraphs)


def _rank_key(source: dict[str, object]) -> tuple[float, str]:
    """Score descending, then chunk_id ascending (the pinned tiebreak)."""
    raw_score = source.get("score")
    score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.0
    return (-score, str(source.get("chunk_id", "")))


def _lead_sentences(text: str) -> list[str]:
    """The first non-empty sentences of one block (the pinned count)."""
    # Loaded on first use: the notebook chain costs about 300 ms of
    # import time and only a real answer needs it (Wave 0c boot path).
    from corpus_kb.research.notebook import _SENTENCE_SPLIT_RE

    parts = _SENTENCE_SPLIT_RE.split(text.strip())
    lead: list[str] = []
    for part in parts:
        sentence = part.strip()
        if not sentence:
            continue
        lead.append(sentence)
        if len(lead) == EXTRACTIVE_SENTENCES_PER_BLOCK:
            break
    return lead
