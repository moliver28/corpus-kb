"""Coder prompt template engine tests (prompt-templating lane).

Covers: parse + template id, render (variables, conditionals, strict
undefined, trailing newline), the sandbox (attribute traversal must
raise, never leak), the profile coder block, resolve, and the templated
coder window (ceiling, truncation, projection, byte-identical default).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from corpus_kb.chunking.hierarchy import estimate_tokens
from corpus_kb.coding.coder_window import build_window
from corpus_kb.coding.prompt_templates import (
    PromptTemplate,
    parse_prompt_template,
    render,
    resolve_coder_template,
)
from corpus_kb.errors import ValidationError
from corpus_kb.profiles.blocks import parse_coder
from corpus_kb.profiles.loader import CoderPromptSpec, IngestionProfile

_CODE_ROW = {
    "code_id": "CTRL-001",
    "brief_definition": "Control procedure.",
    "inclusion_criteria": "Mentions control steps.",
    "exclusion_criteria": "No control mention.",
}

# Byte-identical golden for the default (template=None) path, captured
# from origin's registry render (develop 3ab974a6). The default path must
# never move.
_GOLDEN_DEFAULT_WINDOW = (
    "You are coding one transcript turn against candidate codes.\n"
    "\n"
    "Candidate codes:\n"
    "- CTRL-001\n"
    "  definition: Control procedure.\n"
    "  include when: Mentions control steps.\n"
    "  exclude when: No control mention.\n"
    "\n"
    "Target chunk:\n"
    "Participant: We tested the control quarterly.\n"
    "\n"
    "Output contract: reply with JSON only. Judge EVERY candidate code above\n"
    "independently and return exactly one entry per code_id, each with the\n"
    "decision key FIRST:\n"
    '{"decisions": [{"code_id": str, "decision": "assign"|"reject", "confidence": 0.0-1.0, '
    '"evidence_quote": str|null, "rationale": str}, ...]}\n'
    "\n"
    "Each evidence_quote must be a verbatim substring of the target chunk, and\n"
    "must quote only the participant's own words, never a moderator question.\n"
    "\n"
    'Worked example — chunk "Participant: We tested the control quarterly." with\n'
    "candidate codes CTRL-001 and PROC-003 gives\n"
    '{"decisions": [{"code_id": "CTRL-001", "decision": "assign", "confidence": 0.92, '
    '"evidence_quote": "We tested the control quarterly", '
    '"rationale": "Participant states the control was tested."}, '
    '{"code_id": "PROC-003", "decision": "reject", "confidence": 0.90, '
    '"evidence_quote": null, '
    '"rationale": "No documented procedure is described in this turn."}]}'
)


def _template(text: str) -> PromptTemplate:
    return PromptTemplate(text=text, name="test")


# --- parse and template id -------------------------------------------------


def test_parse_rejects_unknown_keys() -> None:
    with pytest.raises(ValidationError) as exc:
        parse_prompt_template({"text": "x", "style": "no"})
    assert "unknown keys" in str(exc.value)


def test_parse_rejects_empty_text() -> None:
    with pytest.raises(ValidationError):
        parse_prompt_template({"text": "   "})


def test_parse_rejects_syntax_errors_with_line() -> None:
    with pytest.raises(ValidationError) as exc:
        parse_prompt_template({"text": "{% if %}"})
    assert "does not parse" in str(exc.value)
    assert "line 1" in str(exc.value)


def test_template_id_is_sha256_prefix() -> None:
    text = "Hello {{ name }}"
    parsed = parse_prompt_template({"text": text})
    expected = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    assert parsed.template_id == expected
    assert len(parsed.template_id) == 16


# --- render ----------------------------------------------------------------


def test_render_substitutes_variables() -> None:
    assert render(_template("Code: {{ code }}"), {"code": "CTRL-001"}) == "Code: CTRL-001"


def test_render_conditional_present_and_absent() -> None:
    text = "A{% if ctx %} [{{ ctx }}]{% endif %} B"
    assert render(_template(text), {"ctx": "x"}) == "A [x] B"
    assert render(_template(text), {"ctx": ""}) == "A B"


def test_render_unknown_variable_raises() -> None:
    with pytest.raises(ValidationError):
        render(_template("Hello {{ name }}"), {})


def test_render_unknown_variable_names_the_problem() -> None:
    with pytest.raises(ValidationError) as exc:
        render(_template("Hello {{ name }}"), {})
    assert "name" in str(exc.value)


def test_render_keeps_trailing_newline() -> None:
    assert render(_template("line\n"), {}) == "line\n"


# --- sandbox ----------------------------------------------------------------


def test_sandbox_blocks_class_traversal() -> None:
    with pytest.raises(ValidationError):
        render(_template("{{ ''.__class__ }}"), {})


def test_sandbox_blocks_mro_chain() -> None:
    with pytest.raises(ValidationError):
        render(_template("{{ ''.__class__.__mro__ }}"), {})


# --- profile coder block ----------------------------------------------------


def test_parse_coder_accepts_inline_prompt() -> None:
    spec = parse_coder({"prompt": "Hi {{ chunk }}"}, "p")
    assert spec is not None
    assert spec.prompt == "Hi {{ chunk }}"
    assert spec.prompt_file is None


def test_parse_coder_requires_exactly_one_key() -> None:
    with pytest.raises(ValidationError):
        parse_coder({"prompt": "a", "prompt_file": "b.txt"}, "p")
    with pytest.raises(ValidationError):
        parse_coder({}, "p")


def test_parse_coder_rejects_unknown_keys_and_non_mapping() -> None:
    with pytest.raises(ValidationError):
        parse_coder({"template": "x"}, "p")
    with pytest.raises(ValidationError):
        parse_coder("inline", "p")


def test_resolve_inline_prompt(tmp_path: Path) -> None:
    profile = IngestionProfile(
        name="p", data_type="interview", coder=CoderPromptSpec(prompt="Hi {{ chunk }}")
    )
    parsed = resolve_coder_template(profile, str(tmp_path))
    assert parsed is not None
    assert render(parsed, {"chunk": "x"}) == "Hi x"


def test_resolve_prompt_file(tmp_path: Path) -> None:
    (tmp_path / "coder_prompt.txt").write_text("Hi {{ chunk }}", encoding="utf-8")
    profile = IngestionProfile(
        name="p", data_type="interview", coder=CoderPromptSpec(prompt_file="coder_prompt.txt")
    )
    parsed = resolve_coder_template(profile, str(tmp_path))
    assert parsed is not None
    assert render(parsed, {"chunk": "x"}) == "Hi x"


def test_resolve_prompt_file_missing(tmp_path: Path) -> None:
    profile = IngestionProfile(
        name="p", data_type="interview", coder=CoderPromptSpec(prompt_file="ghost.txt")
    )
    with pytest.raises(ValidationError):
        resolve_coder_template(profile, str(tmp_path))


def test_resolve_returns_none_without_coder_block() -> None:
    profile = IngestionProfile(name="p", data_type="interview")
    assert resolve_coder_template(profile, "unused") is None


# --- templated coder window --------------------------------------------------


def test_default_path_is_byte_identical() -> None:
    window = build_window("Participant: We tested the control quarterly.", [_CODE_ROW])
    assert window == _GOLDEN_DEFAULT_WINDOW


def test_templated_window_renders_codes_chunk_and_tail() -> None:
    text = (
        "Codes: {% for c in codes %}{{ c.code_id }} {% endfor %}\n"
        "Chunk: {{ chunk }}\n"
        "{% if qa_context %}Context: {{ qa_context }}{% endif %}\n"
        "Reply with JSON."
    )
    window = build_window("chunk text", [_CODE_ROW], template=_template(text))
    assert "CTRL-001" in window
    assert "Chunk: chunk text" in window
    assert "Context:" not in window


def test_templated_window_includes_context_when_given() -> None:
    text = "C:{{ chunk }}|X:{% if qa_context %}{{ qa_context }}{% endif %}|"
    window = build_window("c", [_CODE_ROW], qa_context="prior question", template=_template(text))
    assert window == "C:c|X:prior question|"


def test_templated_window_truncates_to_ceiling() -> None:
    text = "Head\n{{ chunk }}\nTail with the output contract."
    window = build_window("word " * 20_000, [_CODE_ROW], max_tokens=2_000, template=_template(text))
    assert "[truncated]" in window
    assert estimate_tokens(window) <= 2_000


def test_templated_window_keeps_tail_when_truncating() -> None:
    text = "Head\n{{ chunk }}\nTail with the output contract."
    window = build_window("word " * 20_000, [_CODE_ROW], max_tokens=2_000, template=_template(text))
    assert window.endswith("Tail with the output contract.")


def test_templated_window_projection_blocks_extra_fields() -> None:
    row = {**_CODE_ROW, "theory": "secret-theory", "examples": ["secret-example"]}
    text = "{% for c in codes %}{{ c.code_id }}:{{ c.brief_definition }} {% endfor %}"
    window = build_window("c", [row], template=_template(text))
    assert "secret-theory" not in window
    assert "secret-example" not in window


def test_templated_window_rejects_extra_field_access() -> None:
    row = {**_CODE_ROW, "theory": "secret-theory"}
    with pytest.raises(ValidationError):
        build_window("c", [row], template=_template("{{ codes[0].theory }}"))


def test_templated_window_rejects_broken_template() -> None:
    with pytest.raises(ValidationError):
        build_window("c", [_CODE_ROW], template=_template("Hello {{ name }}"))


def test_templated_window_rejects_impossible_ceiling() -> None:
    # The rendered frame alone (about 25 tokens) exceeds the ceiling.
    with pytest.raises(ValueError):
        build_window("c", [_CODE_ROW], max_tokens=10, template=_template("x" * 100))
