"""Compose-time pieces for the streaming ask (the complexity split).

Pure pieces lifted from :func:`corpus_kb.ask.streaming.compose_answer_stream`
so the streaming composer stays inside the repo's complexity gate
(``poe complexity``, xenon --max-absolute C): the LLM stream-event
classifier, the rerank cap, and the extraction-answers degraded final.
Behavior is pinned through the streaming composer's tests
(tests/test_ask_tools.py, tests/test_ask_stream_route.py) — the move
changes no event order or envelope shape.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.ask.bundle import AnswerBundle
from corpus_kb.ask.composer import STATUS_DEGRADED
from corpus_kb.ask.extractive import ANSWER_MODE_EXTRACTIVE, ANSWER_MODE_NONE, extractive_answer
from corpus_kb.ask.steps import abstain
from corpus_kb.contracts.handoff import build_handoff

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from corpus_kb.ask.streaming import AskStreamFinal

__all__ = ["capped_sources", "extractive_final", "llm_stream_piece", "split_pieces"]


async def split_pieces(text: str, limit: int = 40) -> AsyncIterator[str]:
    """Yield ``text`` as word-boundary pieces whose join equals ``text``.

    The /v1 SSE wire's content chunker (moved with the compose pieces;
    ``api/_v1_wire.sse_body`` consumes it).
    """
    piece = ""
    for word in text.split(" "):
        candidate = f"{piece} {word}" if piece else word
        if len(candidate) > limit and piece:
            yield f"{piece} "
            piece = word
        else:
            piece = candidate
    if piece:
        yield piece


def capped_sources(
    sources: list[dict[str, object]], max_sources: int | None
) -> list[dict[str, object]]:
    """The rerank cap (issue #540): truncate AFTER rerank, in rerank order."""
    if max_sources is not None and max_sources < len(sources):
        return sources[:max_sources]
    return sources


def llm_stream_piece(event: object) -> tuple[str, str, bool]:
    """``(piece, reported_model, error)`` for one LLM stream event.

    The degrade contract: an error event marks the seam failed and
    reports the model string it carried; a non-dict event is skipped.
    """
    if not isinstance(event, dict):
        return "", "", False
    if event.get("error"):
        return "", str(event.get("model", "") or ""), True
    message = event.get("message")
    piece = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(piece, str) and piece:
        return piece, "", False
    return "", "", False


def extractive_final(
    sources: list[dict[str, object]],
    model: str,
    note: str,
    degraded: dict[str, object],
    rewrites: list[str] | None,
    failed: bool,
) -> AskStreamFinal:
    """The extraction-answers degraded final (no grounded sentences).

    The mode rides the extract (extractive when it produced text, none
    when it did not). W10: the handoff rides the failed-seam path only;
    the evidence rows are the caller's answer units.
    """
    from corpus_kb.ask.streaming import AskStreamFinal

    extract = extractive_answer(sources)
    return AskStreamFinal(
        AnswerBundle(
            STATUS_DEGRADED,
            extract,
            [],
            sources,
            abstain(),
            model,
            note,
            degraded,
            rewrites,
            ANSWER_MODE_EXTRACTIVE if extract else ANSWER_MODE_NONE,
            # W10: the handoff rides the failed-seam path only; the
            # evidence rows are the caller's answer units.
            handoff=build_handoff("ask", note, sources, "verify_answer") if failed else None,
        )
    )
