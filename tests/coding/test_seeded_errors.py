"""Seeded-error engine tests: apply_spec over recorded fixtures, ledger.

The coder client rides an injected callable. The replay fake reads
SHA256-keyed JSONL fixtures from ``tests/fixtures/seeded_recorded`` (one
``{"reply": ...}`` line per attempt, in order) — the recorded pattern of
``tests/fixtures/langextract_recorded``. No live Ollama call happens.

Each replay run seeds a real plan: the fixture files are written per
planned assignment (slot order), so the plan, the fixtures, and the
assertions all derive from the same deterministic draw.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from corpus_kb.coding.seeded_errors import apply_spec, load_ledger
from corpus_kb.coding.seeded_ledger import LedgerRow, write_ledger
from corpus_kb.coding.seeded_pack import load_pack
from corpus_kb.coding.seeded_plan import SeededErrorSpec, SeededUnit, build_plan
from corpus_kb.coding.seeded_prompt import build_creation_prompt
from corpus_kb.errors import NotFoundError, ValidationError

_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "seeded_recorded"
_PACK = load_pack()

_TXT_AFTER = "We tested the control once. The results go to the audit committee."
_TXT_TEXT = "We tested the control every quarter. The results go to the audit committee."
_TXT_POOL = tuple(SeededUnit(unit_id=f"u-t{i:02d}", text=_TXT_TEXT) for i in range(20))
_QTE_POOL = tuple(
    SeededUnit(
        unit_id=f"u-q{i:02d}",
        text="We tested the control quarterly and we signed the report.",
        evidence_quote="We tested the control quarterly",
    )
    for i in range(10)
)

_TXT_SPEC = SeededErrorSpec(
    data_type="interview",
    error_types={"SE-TXT-01": 1.0},
    sample_size=4,
    rng_seed=7,
    unit_ids=[u.unit_id for u in _TXT_POOL],
)
_QTE_SPEC = SeededErrorSpec(
    data_type="interview",
    error_types={"SE-QTE-01": 1.0},
    sample_size=1,
    rng_seed=7,
    unit_ids=[u.unit_id for u in _QTE_POOL],
)


def _reply(unit_id: str, type_id: str, field: str, op: str, before: str, after: str) -> str:
    return json.dumps(
        {
            "unit_id": unit_id,
            "type_id": type_id,
            "field": field,
            "op": op,
            "before_span": before,
            "after_span": after,
            "after_value": None,
        }
    )


def _txt_reply(unit_id: str, before: str, after: str) -> str:
    return _reply(unit_id, "SE-TXT-01", "turn_text", "replace_span", before, after)


def _txt_replies(slot: int, unit_id: str) -> tuple[str, ...]:
    """Recorded replies per panel slot: accept, retry-accept, drop, accept."""
    if slot == 0:
        return (_txt_reply(unit_id, "every quarter", "once"),)
    if slot == 1:
        wrong_echo = _reply(unit_id, "SE-TXT-01", "turn_text", "replace_span", "We", "The vendor")
        wrong_echo = json.loads(wrong_echo)
        wrong_echo["unit_id"] = "WRONG"
        return (json.dumps(wrong_echo), _txt_reply(unit_id, "every quarter", "once"))
    if slot == 2:
        refusal = '{"error": "no qualifier found"}'
        missing_keys = json.dumps({"unit_id": unit_id, "type_id": "SE-TXT-01"})
        return (refusal, missing_keys, _txt_reply(unit_id, "absent phrase", "x"))
    return (_txt_reply(unit_id, "every quarter", "once"),)


def _qte_replies(slot: int, unit_id: str) -> tuple[str, ...]:
    del slot
    return (
        _reply(
            unit_id,
            "SE-QTE-01",
            "evidence_quote",
            "replace_span",
            "We tested the control quarterly",
            "The control was tested four times a year",
        ),
    )


ReplyTable = Callable[[int, str], tuple[str, ...]]

REPLAY_RUNS: tuple[tuple[str, SeededErrorSpec, tuple[SeededUnit, ...], ReplyTable], ...] = (
    ("txt-run", _TXT_SPEC, _TXT_POOL, _txt_replies),
    ("qte-run", _QTE_SPEC, _QTE_POOL, _qte_replies),
)


def _scenario_prompt(unit: SeededUnit, type_id: str) -> str:
    etype = _PACK.types[type_id]
    return build_creation_prompt(
        _PACK,
        etype,
        unit.unit_id,
        unit.text,
        speaker_role=unit.speaker_role,
        evidence_quote=unit.evidence_quote,
        context_text=unit.context_text,
        definition_text=unit.definition_text,
    )


class RecordedLlm:
    """Fixture-backed fake coder client. SHA256-keyed, replay only."""

    def __init__(self, fixture_dir: Path) -> None:
        self._fixture_dir = fixture_dir
        self._cursor: dict[str, int] = {}

    async def __call__(self, prompt: str) -> str:
        key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        path = self._fixture_dir / f"{key}.jsonl"
        if not path.is_file():
            raise FileNotFoundError(f"No recorded fixture for prompt hash {key}")
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        index = self._cursor.get(key, 0)
        if index >= len(lines):
            raise FileNotFoundError(f"Recorded fixture exhausted for prompt hash {key}")
        self._cursor[key] = index + 1
        return str(json.loads(lines[index])["reply"])


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def test_apply_spec_txt_run_replays_recorded_fixture(tmp_path) -> None:
    """The txt run accepts three seeds and drops one, all fixture-backed."""
    result = await apply_spec(_TXT_SPEC, _TXT_POOL, RecordedLlm(_FIXTURE_DIR), tmp_path)
    picked = [seed.unit_id for seed in result.plan.assignments]
    assert len(picked) == 4
    by_unit = {seed.unit_id: seed for seed in result.accepted}
    drops = {seed.unit_id: seed for seed in result.dropped}
    assert set(drops) == {picked[2]}
    assert drops[picked[2]].attempts == 3
    assert "substring_before" in drops[picked[2]].reason
    assert set(by_unit) == {picked[0], picked[1], picked[3]}
    for unit_id in by_unit:
        assert by_unit[unit_id].after == _TXT_AFTER
        assert by_unit[unit_id].before_digest == _sha256(by_unit[unit_id].before)
    rows = load_ledger(result.ledger_path)
    assert len(rows) == 4
    accepted_rows = [row for row in rows if row.accepted]
    assert {row.after for row in accepted_rows} == {_TXT_AFTER}
    dropped_rows = [row for row in rows if not row.accepted]
    assert len(dropped_rows) == 1 and dropped_rows[0].after is None
    assert dropped_rows[0].before == _TXT_TEXT


async def test_apply_spec_qte_run_accepts_paraphrase(tmp_path) -> None:
    """The machinery-audit run stores the verified paraphrase."""
    result = await apply_spec(_QTE_SPEC, _QTE_POOL, RecordedLlm(_FIXTURE_DIR), tmp_path)
    assert len(result.accepted) == 1 and not result.dropped
    seed = result.accepted[0]
    assert seed.type_id == "SE-QTE-01"
    assert seed.after == "The control was tested four times a year"
    rows = load_ledger(result.ledger_path)
    assert rows == [
        LedgerRow(
            unit_id=seed.unit_id,
            error_type="SE-QTE-01",
            before=seed.before,
            after=seed.after,
            accepted=True,
        )
    ]


async def test_apply_spec_is_byte_deterministic(tmp_path) -> None:
    """Two runs over the same scenario write identical ledger bytes."""
    one = tmp_path / "one"
    two = tmp_path / "two"
    await apply_spec(_TXT_SPEC, _TXT_POOL, RecordedLlm(_FIXTURE_DIR), one)
    await apply_spec(_TXT_SPEC, _TXT_POOL, RecordedLlm(_FIXTURE_DIR), two)
    assert (one / "seeded_ledger.jsonl").read_bytes() == (two / "seeded_ledger.jsonl").read_bytes()


def test_recorded_llm_fails_loudly_without_fixture(tmp_path) -> None:
    """A missing fixture file fails the fake with a named error."""
    llm = RecordedLlm(tmp_path)
    with pytest.raises(FileNotFoundError, match="No recorded fixture"):
        asyncio.run(llm("any prompt"))


def test_load_ledger_rejects_missing_and_malformed(tmp_path) -> None:
    """The reader fails loud on a missing file and on bad rows."""
    with pytest.raises(NotFoundError):
        load_ledger(tmp_path / "missing.jsonl")
    path = tmp_path / "bad.jsonl"
    path.write_text('{"unit_id": "u"}\n', encoding="utf-8")
    with pytest.raises(ValidationError, match="exact row keys"):
        load_ledger(path)
    path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="not a JSON object"):
        load_ledger(path)


def test_write_ledger_round_trip_and_empty(tmp_path) -> None:
    """Written rows read back equal; an empty ledger writes an empty file."""
    path = tmp_path / "run" / "seeded_ledger.jsonl"
    write_ledger(path, [])
    assert load_ledger(path) == []
    rows = [LedgerRow(unit_id="u", error_type="SE-TXT-01", before="b", after="a", accepted=True)]
    write_ledger(path, rows)
    assert load_ledger(path) == rows


def test_plan_snapshot_round_trips() -> None:
    """The run plan is a stable, JSON-safe value."""
    plan = build_plan(_TXT_SPEC, _PACK, _TXT_POOL)
    snapshot = plan.snapshot()
    assignments = snapshot["assignments"]
    assert isinstance(assignments, list)
    assert len(assignments) == 4
    assert snapshot == json.loads(json.dumps(snapshot))
