"""Creation prompt composition for seeded errors.

One composite prompt per creation: the pack preamble, the unit context, the
type's creation instruction, and the output contract. The composite goes
through the shared coder prompt renderer (``prompt_templates.render``), so
this feature and the coder template feature share one rendering code path.

Pack instructions are plain prose without placeholders, so the pack blocks
ride as render-time variables: Jinja inserts their values but never parses
them as template source. The scaffold below carries the variables.
"""

from __future__ import annotations

from typing import Final

from corpus_kb.coding.prompt_templates import PromptTemplate, render
from corpus_kb.coding.seeded_pack import SeededErrorPack, SeededErrorType

_COMPOSITE_TEXT: Final[str] = """\
{{ preamble }}

Unit id: {{ unit_id }}
Error type: {{ type_id }} ({{ type_name }})
Field: {{ field }}
Operation: {{ op }}

Type definition:
{{ definition }}

Example of the error shape:
Before: {{ example.before }}
After: {{ example.after }}
{% if definition_text %}
Candidate code definition (reference only):
{{ definition_text }}
{% endif %}
{% if speaker_role %}
Current speaker role: {{ speaker_role }}
{% endif %}
{% if evidence_quote %}
Stored evidence quote to replace:
{{ evidence_quote }}
{% endif %}
{% if context_text %}
Preceding context text (reference only):
{{ context_text }}
{% endif %}

Unit text:
{{ unit_text }}

Task:
{{ creation_instruction }}

{{ output_contract }}

{{ refusal_rule }}
"""

_COMPOSITE_TEMPLATE: Final[PromptTemplate] = PromptTemplate(
    text=_COMPOSITE_TEXT, name="seeded-error creation"
)


def build_creation_prompt(
    pack: SeededErrorPack,
    etype: SeededErrorType,
    unit_id: str,
    unit_text: str,
    *,
    speaker_role: str | None = None,
    evidence_quote: str | None = None,
    context_text: str | None = None,
    definition_text: str | None = None,
) -> str:
    """Compose and render the creation prompt for one unit and type.

    Args:
        pack: The loaded seeded-error pack.
        etype: The error type to plant.
        unit_id: The unit the creation targets.
        unit_text: The unit's text field (for codebook units, the row text).
        speaker_role: Stored speaker role, for the speaker_label family.
        evidence_quote: Stored evidence quote, for the evidence_quote family.
        context_text: Preceding context text, for the cross_context type.
        definition_text: Candidate code definition, for the decision family.

    Returns:
        The rendered prompt text.
    """
    variables: dict[str, object] = {
        "preamble": pack.preamble,
        "output_contract": pack.output_contract,
        "refusal_rule": pack.refusal_rule,
        "creation_instruction": etype.creation_instruction,
        "type_id": etype.id,
        "type_name": etype.name,
        "definition": etype.definition,
        "example": {"before": etype.example_before, "after": etype.example_after},
        "field": etype.family,
        "op": etype.op,
        "unit_id": unit_id,
        "unit_text": unit_text,
        "speaker_role": speaker_role or "",
        "evidence_quote": evidence_quote or "",
        "context_text": context_text or "",
        "definition_text": definition_text or "",
    }
    return render(_COMPOSITE_TEMPLATE, variables)
