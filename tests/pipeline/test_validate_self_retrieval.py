"""self_retrieval validator tests: every unit answers its own question.

A unit's question context comes from stamped metadata (``qa_context.question``
or the survey ``question``), or from the open question for research units.
The validator ranks units with the cheap lexical embedder, so these tests
need no Ollama. The mode rides the advisory channel and never raises.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict

from corpus_kb.tools.pipeline.document import IngestDocument
from corpus_kb.tools.pipeline.self_retrieval import (
    lexical_embed,
    question_contexts,
    self_retrieval_findings,
)
from corpus_kb.tools.pipeline.validate import (
    MODES,
    VALIDATOR_ORDER,
    resolve_mode,
    validate_document,
)
from corpus_kb.utils.models import Chunk, Document

DOC_ID = "doc-1"


def _unit(
    text: str,
    chunk_id: str,
    metadata: dict[str, object] | None = None,
) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        document_id=DOC_ID,
        text=text,
        source_type="text",
        metadata=metadata or {},
    )


def _doc(chunks: list[Chunk]) -> IngestDocument:
    text = "\n\n".join(chunk.text for chunk in chunks)
    return IngestDocument(
        document=Document(path="t", source_type="text", content=text, size_bytes=len(text)),
        text=text,
        file_hash="0" * 64,
        source_type="text",
        path="t",
        chunks=chunks,
    )


class TestCheapEmbedder:
    def test_same_text_same_vector(self) -> None:
        assert lexical_embed("the refund window") == lexical_embed("the refund window")

    def test_vector_is_unit_length(self) -> None:
        vector = lexical_embed("the refund window is thirty days")
        norm = math.sqrt(sum(value * value for value in vector))
        assert math.isclose(norm, 1.0, rel_tol=1e-12)

    def test_empty_text_is_the_zero_vector(self) -> None:
        vector = lexical_embed("   ")
        assert vector and all(value == 0.0 for value in vector)

    def test_shared_words_score_higher_than_unrelated_text(self) -> None:
        from corpus_kb.tools.pipeline.self_retrieval import _cosine

        query = lexical_embed("refund window")
        related = lexical_embed("the refund window is thirty days")
        unrelated = lexical_embed("the design team owns onboarding")
        assert _cosine(query, related) > _cosine(query, unrelated)


class TestQuestionContexts:
    def test_transcript_qa_context_is_read(self) -> None:
        chunk = _unit(
            "Moderator: How long? P1: Ten minutes.",
            "c1",
            {"qa_context": {"question": "How long?", "exchange_id": "exchange-0001"}},
        )
        assert question_contexts(_doc([chunk])) == {0: "How long?"}

    def test_survey_question_metadata_is_read(self) -> None:
        chunk = _unit("Q: How long?\nA: Ten minutes.", "c1", {"question": "How long?"})
        assert question_contexts(_doc([chunk])) == {0: "How long?"}

    def test_blank_metadata_question_is_ignored(self) -> None:
        chunk = _unit("plain", "c1", {"qa_context": {"question": "   "}})
        assert question_contexts(_doc([chunk])) == {}

    def test_research_units_inherit_the_open_question(self) -> None:
        chunks = [
            _unit("How long did the interview last?", "c1", {"seq": 0, "speaker": "Moderator"}),
            _unit("About forty-five minutes.", "c2", {"seq": 1, "speaker": "P1"}),
            _unit("I liked the coffee in the lobby.", "c3", {"seq": 2, "speaker": "P2"}),
        ]
        contexts = question_contexts(_doc(chunks))
        question = "How long did the interview last?"
        assert contexts == {1: question, 2: question}

    def test_plain_chunks_without_metadata_are_skipped(self) -> None:
        chunks = [_unit("just text", "c1"), _unit("more text", "c2")]
        assert question_contexts(_doc(chunks)) == {}


class TestSelfRetrieval:
    def test_unit_that_answers_its_question_passes(self) -> None:
        chunks = [
            _unit(
                "Budget: the study budget is fifty thousand dollars.",
                "c1",
                {"qa_context": {"question": "What is the study budget?"}},
            ),
            _unit(
                "Timeline: the study happens from March to June.",
                "c2",
                {"qa_context": {"question": "When does the study happen?"}},
            ),
        ]
        assert self_retrieval_findings(_doc(chunks)) == []

    def test_unit_outranked_by_another_context_is_reported(self) -> None:
        chunks = [
            _unit(
                "Customers may return items within thirty days.",
                "c1",
                {"qa_context": {"question": "What is the refund window?"}},
            ),
            _unit(
                "Refunds work at the desk; the refund window is thirty days for most items.",
                "c2",
                {"qa_context": {"question": "How do refunds work?"}},
            ),
        ]
        findings = self_retrieval_findings(_doc(chunks))
        assert [(finding.code, finding.chunk_id) for finding in findings] == [
            ("question-not-retrieved", "c1")
        ]
        assert findings[0].severity == "warning"
        assert "c2" in findings[0].detail

    def test_sibling_answers_share_the_context(self) -> None:
        """One exchange answers through its best unit; a weak sibling is not failed."""
        chunks = [
            _unit(
                "The refund window is thirty days.",
                "c1",
                {"qa_context": {"question": "What is the refund window?"}},
            ),
            _unit(
                "See the policy page.",
                "c2",
                {"qa_context": {"question": "What is the refund window?"}},
            ),
        ]
        assert self_retrieval_findings(_doc(chunks)) == []

    def test_units_without_question_context_are_skipped(self) -> None:
        chunks = [_unit("plain text about refunds", "c1"), _unit("more text", "c2")]
        assert self_retrieval_findings(_doc(chunks)) == []

    def test_one_unit_needs_no_retrieval(self) -> None:
        chunk = _unit("x", "c1", {"qa_context": {"question": "unrelated words entirely"}})
        assert self_retrieval_findings(_doc([chunk])) == []

    def test_findings_are_deterministic(self) -> None:
        chunks = [
            _unit("alpha", "c1", {"qa_context": {"question": "refund window"}}),
            _unit("refund window policy", "c2", {"qa_context": {"question": "other"}}),
        ]
        one = self_retrieval_findings(_doc(chunks))
        two = self_retrieval_findings(_doc(chunks))
        assert json.dumps([asdict(f) for f in one]) == json.dumps([asdict(f) for f in two])


class TestModeSemantics:
    def test_resolve_mode_accepts_self_retrieval(self) -> None:
        assert resolve_mode("self_retrieval") == "self_retrieval"

    def test_mode_is_in_modes(self) -> None:
        assert "self_retrieval" in MODES

    def test_mode_rides_next_to_transcript_meta(self) -> None:
        assert VALIDATOR_ORDER == (
            "transcript_meta",
            "self_retrieval",
            "offset_invariant",
            "coverage",
            "budget",
        )

    def test_mode_never_raises(self) -> None:
        def broken(_text: str) -> list[float]:
            raise RuntimeError("embedder down")

        chunk = _unit("x", "c1", {"qa_context": {"question": "q"}})
        findings = self_retrieval_findings(_doc([chunk]), embed=broken)
        assert [finding.code for finding in findings] == ["validator-error"]

    def test_summary_lists_self_retrieval(self) -> None:
        report = validate_document(_doc([_unit("ok", "c1")]), "self_retrieval")
        assert report["mode"] == "self_retrieval"
        assert [v["name"] for v in report["validators"]][:2] == [
            "transcript_meta",
            "self_retrieval",
        ]
