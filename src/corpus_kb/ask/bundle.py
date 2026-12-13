"""The ask envelope bundle (moved from composer, W10 size split).

One class, serialized identically on every surface. ``composer`` and
``streaming`` construct it; the surfaces serialize ``to_payload()``.
The conditional keys under ``result`` (``query_rewrites``,
``answer_mode``, ``handoff``) appear only when set, so the success and
empty shapes stay byte-identical.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["AnswerBundle"]


@dataclass(frozen=True)
class AnswerBundle:
    """The ask operation's outcome, serialized identically on every surface."""

    status: str
    answer: str
    sentences: list[dict[str, object]]
    sources: list[dict[str, object]]
    verify: dict[str, object]
    model: str
    note: str | None
    degraded_excluded: dict[str, object]
    # Issue #136: the multi-query rewrites actually used (the honest
    # receipt that fusion ran). Emitted under ``result`` only when set, so
    # the flag-off ask payload shape is unchanged.
    query_rewrites: list[str] | None = None
    # Design v3.1 D2/W3: how ``result.answer`` was produced. Emitted under
    # ``result`` only when set (the dead-generate path), so success and
    # empty payloads stay byte-identical.
    answer_mode: str | None = None
    # W10: the agent handoff rides the dead-generate path only (the
    # generation-unavailable note). Success, empty, and the citable-
    # sentence degrade (the model answered) stay byte-identical.
    handoff: dict[str, object] | None = None

    def to_payload(self) -> dict[str, object]:
        """The uniform envelope: ``{status, result, degraded_excluded}``."""
        result: dict[str, object] = {
            "answer": self.answer,
            "sentences": [dict(sentence) for sentence in self.sentences],
            "sources": [dict(source) for source in self.sources],
            "verify": dict(self.verify),
            "model": self.model,
            "note": self.note,
        }
        if self.query_rewrites:
            result["query_rewrites"] = list(self.query_rewrites)
        if self.answer_mode is not None:
            result["answer_mode"] = self.answer_mode
        if self.handoff is not None:
            result["handoff"] = dict(self.handoff)
        return {
            "status": self.status,
            "result": result,
            "degraded_excluded": dict(self.degraded_excluded),
        }
