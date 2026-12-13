"""Prompt-test handler tests: window paths, summaries, optional blocks.

The model call rides the injected ``call_fn`` and the unit read rides a
monkeypatched ``read_units``, so no Ollama and no store take part. The
seeded block exercises the real pack, the real ledger reader, and the
real estimator end to end.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from corpus_kb.coding.seeded_ledger import LedgerRow, write_ledger
from corpus_kb.errors import ValidationError
from corpus_kb.handlers import prompt_test_handler
from corpus_kb.handlers.prompt_test_handler import PromptTestHandler

TENANT_ID = "00000000-0000-0000-0000-000000000001"

CODES = [
    {
        "code_id": "code-1",
        "brief_definition": "Control procedure.",
        "inclusion_criteria": "Mentions control steps.",
        "exclusion_criteria": "No control mention.",
    }
]

_VALID_REPLY = {
    "decisions": [
        {
            "code_id": "code-1",
            "decision": "assign",
            "confidence": 0.9,
            "evidence_quote": "control steps",
            "rationale": "stated",
        }
    ]
}


def _canned_call(
    windows: list[str],
) -> Callable[[str], Awaitable[dict[str, Any]]]:
    """A coder double that records windows and answers by content."""

    async def call(window: str) -> dict[str, Any]:
        windows.append(window)
        if "BOOM" in window:
            return {"error": "model down"}
        if "NOJSON" in window:
            return {"decisions": "not a list"}
        if "BAD" in window:
            return {
                "decisions": [
                    {
                        "code_id": "code-1",
                        "decision": "reject",
                        "confidence": 0.8,
                        "evidence_quote": None,
                        "rationale": "changed",
                    }
                ]
            }
        return json.loads(json.dumps(_VALID_REPLY))

    return call


@pytest.fixture
def two_units(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two canned corpus units, in deterministic chunk-id order."""

    async def canned_units(
        pool: Any, tenant_id: Any, unit_ids: Any, sample_n: int
    ) -> list[dict[str, Any]]:
        return [
            {"chunk_id": "00000000-0000-0000-0000-00000000000a", "text": "unit one text"},
            {"chunk_id": "00000000-0000-0000-0000-00000000000b", "text": "unit two text"},
        ]

    monkeypatch.setattr(prompt_test_handler, "read_units", canned_units)


def _handler() -> PromptTestHandler:
    return PromptTestHandler(pool=object())


async def test_envelope_shape_and_summary(two_units: None) -> None:
    windows: list[str] = []
    result = await _handler().handle_prompt_test(
        TENANT_ID, CODES, sample_n=2, call_fn=_canned_call(windows)
    )
    assert result["status"] == "success"
    assert result["units_tested"] == 2
    assert result["reliability_alpha"] is None
    assert result["seeded_errors"] is None
    assert len(result["decisions"]) == 2
    row = result["decisions"][0]
    assert row["error_kind"] is None
    assert row["decisions"][0]["code_id"] == "code-1"
    assert row["decisions"][0]["decision"] == "assign"
    summary = result["summary"]
    assert summary["model_errors"] == 0
    assert summary["parse_failures"] == 0
    assert summary["codes"]["code-1"]["assign"] == 2
    assert summary["codes"]["code-1"]["mean_confidence"] == pytest.approx(0.9)


async def test_default_window_path(two_units: None) -> None:
    windows: list[str] = []
    await _handler().handle_prompt_test(TENANT_ID, CODES, sample_n=1, call_fn=_canned_call(windows))
    assert "You are coding one transcript turn against candidate codes." in windows[0]
    assert "code-1" in windows[0]
    assert "unit one text" in windows[0]


async def test_template_renders_codes_and_chunk(two_units: None) -> None:
    windows: list[str] = []
    template = "Codes: {% for c in codes %}{{ c.code_id }} {% endfor %}\nChunk: {{ chunk }}"
    await _handler().handle_prompt_test(
        TENANT_ID, CODES, template=template, sample_n=1, call_fn=_canned_call(windows)
    )
    assert windows[0] == "Codes: code-1 \nChunk: unit one text"


async def test_broken_template_fails_typed(two_units: None) -> None:
    with pytest.raises(ValidationError):
        await _handler().handle_prompt_test(TENANT_ID, CODES, template="{% if %}")


async def test_unknown_variable_fails_typed(two_units: None) -> None:
    with pytest.raises(ValidationError):
        await _handler().handle_prompt_test(TENANT_ID, CODES, template="Hi {{ name }}")


async def test_sandbox_blocks_traversal(two_units: None) -> None:
    with pytest.raises(ValidationError):
        await _handler().handle_prompt_test(TENANT_ID, CODES, template="{{ ''.__class__ }}")


async def test_codes_validation() -> None:
    for bad in (
        [],
        "nope",
        CODES * 6,
        [{"code_id": "code-1"}],
        [
            {
                "code_id": "",
                "brief_definition": "b",
                "inclusion_criteria": "i",
                "exclusion_criteria": "e",
            }
        ],
    ):
        with pytest.raises(ValidationError):
            await _handler().handle_prompt_test(TENANT_ID, bad)


async def test_sample_n_bounds(two_units: None) -> None:
    for bad in (-1, 101):
        with pytest.raises(ValidationError):
            await _handler().handle_prompt_test(TENANT_ID, CODES, sample_n=bad)


async def test_model_error_counts_as_model_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[str] = []

    async def canned_units(
        pool: Any, tenant_id: Any, unit_ids: Any, sample_n: int
    ) -> list[dict[str, Any]]:
        return [{"chunk_id": "00000000-0000-0000-0000-00000000000a", "text": "BOOM please fail"}]

    monkeypatch.setattr(prompt_test_handler, "read_units", canned_units)
    result = await _handler().handle_prompt_test(
        TENANT_ID, CODES, sample_n=1, call_fn=_canned_call(windows)
    )
    assert result["decisions"][0]["error_kind"] == "model"
    assert result["summary"]["model_errors"] == 1
    assert result["decisions"][0]["decisions"] == []


async def test_parse_failure_counts_as_parse_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[str] = []

    async def canned_units(
        pool: Any, tenant_id: Any, unit_ids: Any, sample_n: int
    ) -> list[dict[str, Any]]:
        return [{"chunk_id": "00000000-0000-0000-0000-00000000000a", "text": "NOJSON"}]

    monkeypatch.setattr(prompt_test_handler, "read_units", canned_units)
    result = await _handler().handle_prompt_test(
        TENANT_ID, CODES, sample_n=1, call_fn=_canned_call(windows)
    )
    assert result["decisions"][0]["error_kind"] == "parse"
    assert result["summary"]["parse_failures"] == 1


async def test_reliability_block_rides_the_envelope(
    two_units: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned = {"status": "success", "overall": {"alpha": 0.82}}

    async def canned_reliability(self: Any, tenant_id: Any, **kwargs: Any) -> dict[str, Any]:
        return canned

    from corpus_kb.handlers.coding_handler import CodingHandler

    monkeypatch.setattr(CodingHandler, "handle_reliability", canned_reliability)
    result = await _handler().handle_prompt_test(
        TENANT_ID, CODES, sample_n=1, reliability=True, call_fn=_canned_call([])
    )
    assert result["reliability_alpha"] == canned


# --- the seeded-error block ---------------------------------------------------


def _ledger_rows() -> list[LedgerRow]:
    rows = []
    for i in range(30):
        if i < 8:
            after = "BOOM seeded text"
        elif i < 16:
            after = "BAD seeded text"
        else:
            after = "seeded text"
        rows.append(
            LedgerRow(
                unit_id=f"u{i}",
                error_type="SE-TXT-01",
                before="clean text",
                after=after,
                accepted=True,
            )
        )
    return rows


def _write_ledger(tmp_path: Path, rows: list[LedgerRow]) -> str:
    path = tmp_path / "seeded_ledger.jsonl"
    write_ledger(path, rows)
    return str(path)


async def test_seeded_block_reports_corrected(tmp_path: Path) -> None:
    windows: list[str] = []
    ledger = _write_ledger(tmp_path, _ledger_rows())
    result = await _handler().handle_prompt_test(
        TENANT_ID,
        CODES,
        sample_n=0,
        ledger=ledger,
        remainder_accepted=90,
        remainder_total=100,
        call_fn=_canned_call(windows),
    )
    report = result["seeded_errors"]
    assert report is not None
    assert report["status"] == "corrected"
    pooled = report["pooled"]
    # alpha 1.0 (all clean passes ship), s 22/30, beta 8/30.
    assert pooled["alpha"] == pytest.approx(1.0)
    assert pooled["s"] == pytest.approx(22 / 30)
    assert pooled["beta"] == pytest.approx(8 / 30)
    rho = (0.9 - 1.0) / (22 / 30 - 1.0)
    assert report["rho_hat"] == pytest.approx(rho, abs=1e-12)
    assert report["pi_hat"] == pytest.approx(1 - (8 / 30) * rho / 0.9, abs=1e-12)
    # Both runs coded every text panel unit: 60 model calls.
    assert len(windows) == 60


async def test_seeded_block_requires_remainder_counts(tmp_path: Path) -> None:
    ledger = _write_ledger(tmp_path, _ledger_rows())
    with pytest.raises(ValidationError):
        await _handler().handle_prompt_test(
            TENANT_ID, CODES, sample_n=0, ledger=ledger, call_fn=_canned_call([])
        )


async def test_seeded_block_audits_other_families_and_drops(tmp_path: Path) -> None:
    rows = _ledger_rows()
    rows.append(
        LedgerRow(
            unit_id="spk-1",
            error_type="SE-SPK-01",
            before="participant",
            after="moderator",
            accepted=True,
        )
    )
    rows.append(
        LedgerRow(unit_id="drop-1", error_type="SE-TXT-01", before="b", after=None, accepted=False)
    )
    ledger = _write_ledger(tmp_path, rows)
    result = await _handler().handle_prompt_test(
        TENANT_ID,
        CODES,
        sample_n=0,
        ledger=ledger,
        remainder_accepted=90,
        remainder_total=100,
        call_fn=_canned_call([]),
    )
    report = result["seeded_errors"]
    assert report is not None
    panel = report["panel"]
    assert panel["dropped_total"] == 1
    assert panel["types"]["SE-SPK-01"]["measured"] == 0
    assert panel["types"]["SE-SPK-01"]["not_measured"] == 1
    assert panel["types"]["SE-TXT-01"]["measured"] == 30
    assert report["status"] == "corrected"


async def test_seeded_block_rejects_unknown_type(tmp_path: Path) -> None:
    rows = [LedgerRow(unit_id="x1", error_type="SE-XX-99", before="b", after="a", accepted=True)]
    ledger = _write_ledger(tmp_path, rows)
    with pytest.raises(ValidationError):
        await _handler().handle_prompt_test(
            TENANT_ID,
            CODES,
            sample_n=0,
            ledger=ledger,
            remainder_accepted=90,
            remainder_total=100,
            call_fn=_canned_call([]),
        )


async def test_tool_layer_validates_input_types() -> None:
    from corpus_kb.tools.prompt_test_tools import coding_prompt_test

    with pytest.raises(ValidationError):
        await coding_prompt_test(object(), "not-a-list")
    with pytest.raises(ValidationError):
        await coding_prompt_test(object(), CODES, unit_ids="not-a-list")


async def test_tool_layer_passes_unit_ids_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    async def canned_units(
        pool: Any, tenant_id: Any, unit_ids: Any, sample_n: int
    ) -> list[dict[str, Any]]:
        seen["unit_ids"] = unit_ids
        seen["sample_n"] = sample_n
        return [{"chunk_id": "00000000-0000-0000-0000-00000000000a", "text": "unit one text"}]

    monkeypatch.setattr(prompt_test_handler, "read_units", canned_units)
    from corpus_kb.tools.prompt_test_tools import coding_prompt_test

    result = await coding_prompt_test(
        object(),
        CODES,
        unit_ids=["00000000-0000-0000-0000-00000000000a"],
        sample_n=3,
        config={},
    )
    assert seen["unit_ids"] == ["00000000-0000-0000-0000-00000000000a"]
    assert seen["sample_n"] == 3
    assert result["units_tested"] == 1
