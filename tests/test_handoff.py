"""The W10 agent handoff: contract, builder, and the seam wirings.

The builder (contracts/handoff.py) pins the five-key value shape and
the 50-item cap with the honest overflow sentence. The wirings prove
the honesty law (W10-4): the dead op's status never moves, and a live
generate step carries no handoff. The verify seam rides the dead-judge
path only (the never-raises judge records its seam failure).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from corpus_kb.contracts.handoff import (
    HANDOFF_ITEM_CAP,
    HANDOFF_VALUE_KEYS,
    build_handoff,
    overflow_sentence,
)
from corpus_kb.domain.models import VerifyAnswerQuery
from corpus_kb.handlers.query_crud_reads import verify_answer
from tests.mock_pg import FakeSqlGateway

TENANT = "00000000-0000-0000-0000-000000000001"


# ---------------------------------------------------------------------------
# The builder contract (W10-2)


def test_builder_pins_the_five_key_shape() -> None:
    block = build_handoff("conflicts_scan", "The judge is down.", [{"a": 1}], "conflicts_resolve")
    assert set(block) == set(HANDOFF_VALUE_KEYS)
    assert block["operation"] == "conflicts_scan"
    assert block["reason"] == "The judge is down."
    assert block["submit"] == "conflicts_resolve"
    assert block["items"] == [{"a": 1}]


def test_builder_caps_and_names_the_remainder() -> None:
    items = [{"n": index} for index in range(HANDOFF_ITEM_CAP + 3)]
    block = build_handoff("ask", "generation down", items, "verify_answer")
    assert len(block["items"]) == HANDOFF_ITEM_CAP
    assert str(block["overflow"]) == (
        f"The list shows the first {HANDOFF_ITEM_CAP} of {HANDOFF_ITEM_CAP + 3} items. "
        "3 more are not shown."
    )


def test_overflow_sentences_stay_short_and_plain() -> None:
    assert overflow_sentence(0) == "All 0 items are shown."
    assert overflow_sentence(1) == "The one item is shown."
    assert overflow_sentence(7) == "All 7 items are shown."
    long = str(overflow_sentence(99))
    for sentence in long.split(". "):
        assert len(sentence.split()) <= 20


# ---------------------------------------------------------------------------
# The verify seam: dead judge vs honest abstain


class _DeadJudge:
    """A wired judge whose seam failed (the W10 detection signal)."""

    def __init__(self) -> None:
        self.seam_error = "connection refused"

    def decompose(self, answer: str) -> list[str]:
        self.seam_error = "connection refused"
        return []


class _LiveJudge:
    """A wired judge whose seam answered."""

    seam_error: str | None = None

    def decompose(self, answer: str) -> list[str]:
        return ["alpha holds"]

    def entail(self, claim: str, cited_texts: list[str]) -> tuple[str, float]:
        return "entailed", 0.9


def _cited_pool() -> FakeSqlGateway:
    from uuid import uuid4 as _uuid4

    return FakeSqlGateway(
        results={
            "SELECT chunk_id, text FROM chunks": [
                {"chunk_id": _uuid4(), "text": "alpha evidence words"},
                {"chunk_id": _uuid4(), "text": "beta evidence words"},
            ]
        }
    )


@pytest.mark.asyncio
async def test_dead_judge_hands_off_the_cited_chunks() -> None:
    pool = _cited_pool()
    result = await verify_answer(
        pool,
        judge=_DeadJudge(),
        query=VerifyAnswerQuery(answer="alpha holds", chunk_ids=[uuid4()]),
    )
    assert result.abstained is True
    block = result.handoff
    assert block is not None
    assert set(block) == set(HANDOFF_VALUE_KEYS)
    assert block["operation"] == "verify_answer"
    assert block["submit"] == "verify_answer"
    assert "judge" in str(block["reason"])
    assert [row["text"] for row in block["items"]] == [
        "alpha evidence words",
        "beta evidence words",
    ]


@pytest.mark.asyncio
async def test_live_judge_and_plain_abstains_carry_no_handoff() -> None:
    pool = _cited_pool()
    live = await verify_answer(
        pool,
        judge=_LiveJudge(),
        query=VerifyAnswerQuery(answer="alpha holds", chunk_ids=[uuid4()]),
    )
    assert live.abstained is False
    assert live.handoff is None

    plain = await verify_answer(
        pool,
        judge=None,
        query=VerifyAnswerQuery(answer="alpha holds", chunk_ids=[uuid4()]),
    )
    assert plain.abstained is True
    assert plain.handoff is None


@pytest.mark.asyncio
async def test_result_dump_hides_the_null_handoff() -> None:
    """exclude_none keeps the healthy result shapes byte-identical."""
    from corpus_kb.domain.models import VerifyAnswerResult

    healthy = VerifyAnswerResult(verdicts=[], groundedness=0.0, abstained=True)
    dumped = healthy.model_dump(mode="json", exclude_none=True)
    assert set(dumped) == {"verdicts", "groundedness", "abstained"}


# ---------------------------------------------------------------------------
# The notebook seam: dead LLM leg


async def test_notebook_dead_llm_carries_the_handoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """The evidence rows are the units; the submit is the op itself."""
    from corpus_kb.research import notebook
    from corpus_kb.tools.notebook_tools import notebook_ask_tool
    from tests.mock_pg import FakeSqlGateway

    canned = [{"n": 1, "doc_id": "d1", "answer": "the finding text"}]

    async def fake_search(pool: Any, embedder: Any, query: Any) -> list[int]:
        return [1]

    async def fake_enrich(pool: Any, tenant_id: Any, citations: Any) -> list[dict[str, object]]:
        return canned

    async def dead_generate(llm: Any, question: str, evidence: Any) -> None:
        return None

    async def live_generate(llm: Any, question: str, evidence: Any) -> list[dict[str, object]]:
        return [{"text": "The finding holds [1].", "citations": [1]}]

    monkeypatch.setattr(notebook, "research_search", fake_search)
    monkeypatch.setattr(notebook, "enrich_citations", fake_enrich)
    monkeypatch.setattr(notebook, "generate_answer", dead_generate)
    pool = FakeSqlGateway()
    out = await notebook_ask_tool("What did users report?", pg_pool=pool, project_id=str(uuid4()))
    assert out["status"] == "evidence"
    block = out["handoff"]
    assert set(block) == set(HANDOFF_VALUE_KEYS)
    assert block["operation"] == "notebook_ask"
    assert block["submit"] == "notebook_ask"
    assert block["items"] == canned
    assert str(block["overflow"]) == "The one item is shown."

    monkeypatch.setattr(notebook, "generate_answer", live_generate)
    answered = await notebook_ask_tool(
        "What did users report?", pg_pool=FakeSqlGateway(), project_id=str(uuid4())
    )
    assert answered["status"] == "answer"
    assert "handoff" not in answered


# ---------------------------------------------------------------------------
# The W10-5 registration pin (moved here from the capped parity file)


def test_handoff_family_registration() -> None:
    """The handoff family is registered before any handler attaches it.

    The nine slice-named ops exist in the catalogue; the key family is
    declared in ``envelopes.py`` (the conditional-key registry) and
    derives from the one string the attach seam writes; the value shape
    is the pinned five-key contract; the only store-backed submit op
    keeps its ``resolved_by`` param. Deviation on record: eight of the
    nine ops have a dead-generate site; ``usability_severity`` is
    lexical-only and never fires the key (pinned below).
    """
    from corpus_kb.contracts import OPERATIONS
    from corpus_kb.contracts.envelopes import HANDOFF_KEYS
    from corpus_kb.contracts.handoff import HANDOFF_ENVELOPE_KEY, attach_handoff

    names = {op.name for op in OPERATIONS}
    expected = {
        "ask",
        "notebook_ask",
        "verify_answer",
        "nli_classify",
        "keyphrases_extract",
        "analysis_route",
        "conflicts_scan",
        "usability_severity",
        "emotion_tag",
    }
    assert expected <= names
    # HANDOFF_KEYS is load-bearing: it derives from the attach seam's
    # key, so the registry and the writers cannot drift apart.
    assert frozenset({HANDOFF_ENVELOPE_KEY}) == HANDOFF_KEYS
    envelope: dict[str, object] = {"status": "unavailable", "reason": "down"}
    attached = attach_handoff(envelope, "nli_classify", [], "nli_classify")
    assert HANDOFF_ENVELOPE_KEY in attached

    block = build_handoff("conflicts_scan", "The judge is down.", [{"a": 1}], "conflicts_resolve")
    assert set(block) == set(HANDOFF_VALUE_KEYS)
    assert block["overflow"] == "The one item is shown."
    assert HANDOFF_ITEM_CAP == 50

    big = build_handoff("ask", "reason", list(range(HANDOFF_ITEM_CAP + 3)), "ask")
    assert len(big["items"]) == HANDOFF_ITEM_CAP
    assert "3 more are not shown" in str(big["overflow"])

    submit_ops = {"conflicts_resolve", "verify_answer", "nli_classify", "keyphrases_extract"}
    assert submit_ops <= names

    # W10-3: the ONE store-backed submit op records the resolver. Its
    # catalogue row must keep the resolved_by param on every surface.
    resolve = next(op for op in OPERATIONS if op.name == "conflicts_resolve")
    assert "resolved_by" in {spec.name for spec in resolve.params}


async def test_usability_severity_never_fires_the_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recorded W10 deviation: severity is lexical-only.

    The nine-op family names it, but the rubric needs no model, so the
    tree holds no dead-generate site for it. Pin BOTH honest outcomes —
    scored and empty — to prove the key stays absent on every path.
    """
    from corpus_kb.labeling.engine import StoredChunk
    from corpus_kb.tools import uxr_method_tools

    def _chunk(chunk_id: str, text: str) -> StoredChunk:
        return StoredChunk(chunk_id=chunk_id, text=text, metadata={})

    async def scored(
        pg_pool: object, tenant_id: str, config: dict[str, object] | None
    ) -> list[StoredChunk]:
        return [_chunk("c1", "The app crashes and loses data."), _chunk("c2", "slow wording")]

    async def empty(
        pg_pool: object, tenant_id: str, config: dict[str, object] | None
    ) -> list[StoredChunk]:
        return []

    monkeypatch.setattr(uxr_method_tools, "_load_texts", scored)
    out = await uxr_method_tools.usability_severity(None, config={}, tenant_id="t")
    assert out["status"] == "success"
    assert "handoff" not in out

    monkeypatch.setattr(uxr_method_tools, "_load_texts", empty)
    out = await uxr_method_tools.usability_severity(None, config={}, tenant_id="t")
    assert out["status"] == "empty"
    assert "handoff" not in out
