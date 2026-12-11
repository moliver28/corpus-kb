"""Authorable coder prompt templates for the deductive coder.

A profile's ``coder:`` block holds one Jinja2 template: inline under
``prompt``, or in a file under ``prompt_file``. ``parse_prompt_template``
turns the text into a ``PromptTemplate``; ``render`` fills it;
``build_window_from_template`` renders the coder window from it;
``resolve_coder_template`` wires a profile to its template.

Templates run in a sandbox, and the sandbox is required, not optional.
Profile YAML is user-authored and shareable, so the renderer must not
expose Python internals: a plain ``str.format`` call on user-controlled
text lets ``{0.__class__}`` attribute traversal reach private objects
(a documented injection vector). The sandbox blocks that access.
Conditionals are native Jinja2 (``{% if %}``); there is no custom
mini-language. Output is deterministic: same text plus same variables
gives the same string.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import StrictUndefined
from jinja2.exceptions import SecurityError, TemplateSyntaxError, UndefinedError
from jinja2.sandbox import SandboxedEnvironment

from corpus_kb.chunking.hierarchy import estimate_tokens
from corpus_kb.coding.window_ceiling import (
    DEFAULT_MAX_WINDOW_TOKENS,
    fit_to_tokens,
    reserve_budget,
)
from corpus_kb.errors import ValidationError
from corpus_kb.profiles.loader import IngestionProfile, safe_profile_path

# One shared environment for every template. Strict about undefined
# names (a typo in a variable must fail loudly), no HTML escaping
# (prompts are plain text), and trailing newlines kept (the template
# ends where its author ends it).
ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)

_KNOWN_TEMPLATE_KEYS: frozenset[str] = frozenset({"text"})


@dataclass(frozen=True)
class PromptTemplate:
    """One validated Jinja2 prompt template.

    ``text`` is the template source. ``name`` labels the template in
    error messages (the profile name, or a test label). ``template_id``
    pins the text: sha256, first 16 hex chars, the same pattern as
    ``RESAMPLE_PROMPT_ID``. Run metadata hashes prompt variants with it.
    """

    text: str
    name: str = ""

    @property
    def template_id(self) -> str:
        """sha256 of the template text, truncated to 16 hex chars."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]


def parse_prompt_template(raw: object, name: str = "") -> PromptTemplate:
    """Parse a plain mapping (PyYAML-loaded) into a validated template.

    The mapping carries one key, ``text``, with the Jinja2 source. The
    text is compiled here, so a syntax error fails at load time with a
    line number, never mid-run.
    """
    label = name or "coder prompt"
    if not isinstance(raw, dict):
        raise ValidationError(
            f"{label} must be a mapping with one key, 'text'.",
            remediation="Write the template text under 'text'.",
        )
    unknown = sorted(set(raw) - _KNOWN_TEMPLATE_KEYS)
    if unknown:
        raise ValidationError(
            f"{label} has unknown keys: {', '.join(unknown)}.",
            remediation="The only allowed key is 'text'.",
        )
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(
            f"{label} text must be a non-empty string.",
            remediation="Write the Jinja2 template text under 'text'.",
        )
    try:
        ENV.from_string(text)
    except TemplateSyntaxError as exc:
        raise ValidationError(
            f"{label} does not parse: {exc.message} at line {exc.lineno}.",
            remediation="Fix the Jinja2 syntax. Then load the profile again.",
        ) from exc
    return PromptTemplate(text=text, name=label)


def render(template: PromptTemplate, variables: dict[str, object]) -> str:
    """Render one template against ``variables``. Deterministic.

    Undefined names, syntax errors, and sandbox blocks all raise
    ``ValidationError`` naming the problem. A sandbox block never leaks
    the object it reached.
    """
    try:
        return ENV.from_string(template.text).render(**variables)
    except (UndefinedError, TemplateSyntaxError, SecurityError) as exc:
        raise ValidationError(
            f"Coder prompt template {template.name or template.template_id} fails: {exc}",
            remediation="Fix the template text. Then load the profile again.",
        ) from exc


def resolve_coder_template(profile: IngestionProfile, profiles_dir: str) -> PromptTemplate | None:
    """Load a profile's coder prompt block into a renderable template.

    Inline prompts parse here. ``prompt_file`` resolves inside the
    profiles directory and parses after the read. Returns None when the
    profile has no coder block.
    """
    spec = profile.coder
    if spec is None:
        return None
    if spec.prompt is not None:
        return parse_prompt_template({"text": spec.prompt}, profile.name)
    prompt_file = spec.prompt_file
    if prompt_file is None:
        # Unreachable through parse_coder, which refuses a block with
        # neither key; kept so the type is honest and the failure is loud.
        raise ValidationError(
            f"Profile {profile.name!r} coder needs 'prompt' or 'prompt_file'.",
            remediation="Set 'prompt:' with the text, or 'prompt_file:' with a file name.",
        )
    path = Path(safe_profile_path(profiles_dir, prompt_file))
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(
            f"Coder prompt file {prompt_file!r} cannot be read: {exc}",
            remediation="Check that the file exists and is readable.",
        ) from exc
    return parse_prompt_template({"text": text}, profile.name)


def build_window_from_template(
    chunk_text: str,
    code_rows: list[dict[str, Any]],
    qa_context: str | None,
    max_tokens: int | None,
    template: PromptTemplate,
) -> str:
    """Render the coder window from an authored template.

    The template text is the whole window. The token-ceiling logic
    matches the fixed window: measure the frame with empty ``chunk`` and
    ``qa_context`` slots, reserve the budget, fit the chunk, let the
    context yield before the chunk, then render again with the fitted
    slots. Cuts carry the ``[truncated]`` marker; the ValueError on an
    impossible ceiling matches the fixed window.

    Render variables: ``codes`` (one mapping per candidate with
    code_id, brief_definition, inclusion_criteria, exclusion_criteria —
    never theory or examples), ``chunk``, and ``qa_context``. Guard the
    optional context with ``{% if qa_context %}``.
    """
    codes: list[dict[str, str]] = [
        {
            "code_id": row["code_id"],
            "brief_definition": row["brief_definition"],
            "inclusion_criteria": row["inclusion_criteria"],
            "exclusion_criteria": row["exclusion_criteria"],
        }
        for row in code_rows
    ]
    variables: dict[str, object] = {"codes": codes, "chunk": "", "qa_context": ""}
    fixed = estimate_tokens(render(template, variables))
    ceiling = DEFAULT_MAX_WINDOW_TOKENS if max_tokens is None else max_tokens
    budget = reserve_budget(ceiling, fixed)
    chunk_fit = fit_to_tokens(chunk_text, budget)
    if chunk_text and not chunk_fit:
        raise ValueError(
            f"Coder window ceiling {ceiling} leaves no room for the target chunk. Raise max_tokens."
        )
    variables["chunk"] = chunk_fit
    if qa_context:
        context_fit = fit_to_tokens(qa_context, budget - estimate_tokens(chunk_fit))
        variables["qa_context"] = context_fit
    return render(template, variables)
