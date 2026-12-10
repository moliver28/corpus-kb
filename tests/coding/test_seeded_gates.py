"""Seeded-error gate tests: reply parser and per-family gate matrix.

Every case exercises the packaged pack and pure gate functions. No model
call happens here; the matrix pins accept and reject shapes per family
(turn_text, classification_decision, speaker_label, evidence_quote,
codebook_definition).
"""

from __future__ import annotations

import pytest
import yaml

from corpus_kb.coding.seeded_gate_checks import (
    CreationCandidate,
    GateContext,
    normalized_span_count,
)
from corpus_kb.coding.seeded_gates import parse_creation_response, validate_candidate
from corpus_kb.coding.seeded_pack import load_pack
from corpus_kb.coding.seeded_plan import SeededUnit
from corpus_kb.errors import ConfigError

_PACK = load_pack()

_TXT = SeededUnit(
    unit_id="u-txt",
    text="We tested the control every quarter. The results go to the audit committee.",
)
_DEC = SeededUnit(unit_id="u-dec", text="We reviewed the process last year.")
_SPK = SeededUnit(
    unit_id="u-spk", text="We tested the control quarterly.", speaker_role="participant"
)
_QTE = SeededUnit(
    unit_id="u-qte",
    text="We tested the control quarterly.",
    evidence_quote="We tested the control quarterly",
)
_QTE_CTX = SeededUnit(
    unit_id="u-qte-ctx",
    text="We tested the control quarterly.",
    evidence_quote="We tested the control quarterly",
    context_text="How often do you test the controls?",
)
_QTE_AMBIG = SeededUnit(
    unit_id="u-qte-ambig",
    text="We tested the control quarterly. We tested the control weekly.",
    evidence_quote="We tested the control quarterly",
)
_DEF = SeededUnit(unit_id="u-def", text="include when: the speaker confirms a documented control")

_UNITS = {u.unit_id: u for u in (_TXT, _DEC, _SPK, _QTE, _QTE_CTX, _QTE_AMBIG, _DEF)}


def _field_value(unit: SeededUnit, family: str) -> str:
    if family == "evidence_quote":
        return unit.evidence_quote or ""
    if family == "speaker_label":
        return unit.speaker_role or ""
    return unit.text


def _ctx(type_id: str, unit_id: str) -> GateContext:
    etype = _PACK.types[type_id]
    unit = _UNITS[unit_id]
    return GateContext(
        etype=etype,
        unit_id=unit.unit_id,
        unit_text=unit.text,
        field_value=_field_value(unit, etype.family),
        context_text=unit.context_text or "",
        speaker_role=unit.speaker_role,
    )


def _candidate(
    type_id: str,
    unit_id: str,
    before: str = "",
    after: str = "",
    after_value: str | None = None,
    *,
    unit_id_override: str | None = None,
) -> CreationCandidate:
    etype = _PACK.types[type_id]
    return CreationCandidate(
        unit_id=unit_id_override or unit_id,
        type_id=type_id,
        field=etype.family,
        op=etype.op,
        before_span=before,
        after_span=after,
        after_value=after_value,
    )


_MATRIX = [
    # turn_text: replace and delete shapes.
    ("SE-TXT-01", "u-txt", "every quarter", "once", None, True, ""),
    ("SE-TXT-01", "u-txt", "every quarter", "every quarter", None, False, "does not change"),
    ("SE-TXT-01", "u-txt", "absent phrase", "x", None, False, "substring_before"),
    ("SE-TXT-01", "u-txt", "every quarter", "", None, False, "replace_span"),
    ("SE-TXT-03", "u-txt", "The results go to the audit committee.", "", None, True, ""),
    ("SE-TXT-03", "u-txt", "control", "kept words", None, False, "delete_span"),
    # classification_decision: insert shape.
    (
        "SE-DEC-01",
        "u-dec",
        "last year",
        "last year, and we follow the documented quarterly procedure.",
        None,
        True,
        "",
    ),
    ("SE-DEC-01", "u-dec", "last year", "and we follow the procedure.", None, False, "contain"),
    # speaker_label: valid, changed role values.
    ("SE-SPK-01", "u-spk", "", "", "moderator", True, ""),
    ("SE-SPK-01", "u-spk", "", "", "participant", False, "equals the stored speaker role"),
    ("SE-SPK-01", "u-spk", "", "", "audience", False, "not a valid speaker role"),
    ("SE-SPK-01", "u-spk", "", "", None, False, "after_value is null"),
    ("SE-SPK-02", "u-spk", "", "", "unknown", True, ""),
    ("SE-SPK-02", "u-spk", "", "", "moderator", False, "needs the unknown role"),
    # evidence_quote: machinery audits. Creation asserts the gate failure.
    (
        "SE-QTE-01",
        "u-qte",
        "We tested the control quarterly",
        "The control was tested four times a year",
        None,
        True,
        "",
    ),
    (
        "SE-QTE-01",
        "u-qte",
        "We tested the control quarterly",
        "We tested the control quarterly",
        None,
        False,
        "does not change",
    ),
    (
        "SE-QTE-02",
        "u-qte-ctx",
        "We tested the control quarterly",
        "How often do you test the controls",
        None,
        True,
        "",
    ),
    (
        "SE-QTE-02",
        "u-qte-ctx",
        "We tested the control quarterly",
        "We tested the control quarterly",
        None,
        False,
        "does not change",
    ),
    (
        "SE-QTE-02",
        "u-qte",
        "We tested the control quarterly",
        "How often do you test the controls",
        None,
        False,
        "no preceding context",
    ),
    (
        "SE-QTE-03",
        "u-qte-ambig",
        "We tested the control quarterly",
        "We tested the control",
        None,
        True,
        "",
    ),
    ("SE-QTE-03", "u-qte-ambig", "We tested the control quarterly", "quarterly", None, False, "1"),
    # codebook_definition: one-word polarity flip.
    ("SE-DEF-01", "u-def", "confirms", "denies", None, True, ""),
    ("SE-DEF-01", "u-def", "confirms", "confirms", None, False, "does not change"),
    ("SE-DEF-01", "u-def", "absent word", "denies", None, False, "substring_before"),
]


@pytest.mark.parametrize(
    ("type_id", "unit_id", "before", "after", "after_value", "expect_ok", "reason"),
    _MATRIX,
)
def test_gate_matrix(
    type_id: str,
    unit_id: str,
    before: str,
    after: str,
    after_value: str | None,
    expect_ok: bool,
    reason: str,
) -> None:
    """Each family accepts its shape and rejects the broken variants."""
    candidate = _candidate(type_id, unit_id, before, after, after_value)
    outcome = validate_candidate(_ctx(type_id, unit_id), candidate)
    if expect_ok:
        assert outcome is None
    else:
        assert outcome is not None and reason in outcome


def test_echo_mismatches_fail() -> None:
    """A wrong echo fails with the field that disagrees."""
    wrong_unit = _candidate("SE-TXT-01", "u-txt", "a", "b", unit_id_override="other")
    unit_outcome = validate_candidate(_ctx("SE-TXT-01", "u-txt"), wrong_unit)
    assert unit_outcome is not None and "unit_id echo mismatch" in unit_outcome
    variant = CreationCandidate(
        unit_id="u-txt",
        type_id="SE-TXT-02",
        field="turn_text",
        op="replace_span",
        before_span="a",
        after_span="b",
        after_value=None,
    )
    type_outcome = validate_candidate(_ctx("SE-TXT-01", "u-txt"), variant)
    assert type_outcome is not None and "type_id echo mismatch" in type_outcome


def test_normalized_span_count_ignores_whitespace() -> None:
    """Whitespace-variant copies count through the shared NFC pass."""
    text = "We tested the  control quarterly."
    assert normalized_span_count(text, "We tested the control") == 1
    assert normalized_span_count("alpha beta alpha", "alpha") == 2
    assert normalized_span_count("nothing here", "missing phrase") == 0


def test_parse_creation_response_accepts_object_and_fence() -> None:
    """Plain and fenced JSON replies parse into a candidate."""
    reply = (
        '{"unit_id": "u-txt", "type_id": "SE-TXT-01", "field": "turn_text", '
        '"op": "replace_span", "before_span": "every quarter", '
        '"after_span": "once", "after_value": null}'
    )
    parsed = parse_creation_response(reply)
    assert parsed.candidate is not None and parsed.candidate.before_span == "every quarter"
    fenced = "```json\n" + reply + "\n```"
    parsed_fenced = parse_creation_response(fenced)
    assert parsed_fenced.candidate is not None


@pytest.mark.parametrize(
    ("reply", "reason_part"),
    [
        ('{"error": "no qualifier found"}', "refused"),
        ("not json at all", "not a JSON object"),
        ('{"unit_id": "u"}', "missing keys"),
        (
            '{"unit_id": "u", "type_id": "t", "field": "f", "op": "o", '
            '"before_span": "b", "after_span": "a", "after_value": null, "note": "x"}',
            "unexpected keys",
        ),
        (
            '{"unit_id": "u", "type_id": "t", "field": "f", "op": "o", '
            '"before_span": 3, "after_span": "a", "after_value": null}',
            "must be a string",
        ),
    ],
)
def test_parse_creation_response_rejects(reply: str, reason_part: str) -> None:
    """Bad replies return a failure reason, never a partial candidate."""
    parsed = parse_creation_response(reply)
    assert parsed.candidate is None
    assert reason_part in parsed.failure


def test_load_pack_rejects_unimplemented_gate(tmp_path) -> None:
    """A pack naming an unimplemented gate fails the load."""
    pack = load_pack()
    assert len(pack.types) == 12
    entry = {
        "id": "SE-X",
        "name": "x",
        "family": "turn_text",
        "op": "replace_span",
        "class": "intrinsic",
        "applies_to": ["interview"],
        "definition": "d",
        "example": {"before": "a", "after": "b"},
        "creation_instruction": "i",
        "verification": ["not_a_gate"],
    }
    payload = "creation_contract:\n  preamble: p\n  output_contract: o\n  refusal_rule: r\n"
    payload += "estimator_defaults:\n  creation_retries: 2\n  contamination_ceiling: 0.2\n"
    payload += "mix_weights:\n  SE-X: 1.0\n"
    payload += "error_types:\n  - " + yaml.safe_dump(entry, default_flow_style=True)
    path = tmp_path / "pack.yaml"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_pack(path)
