"""Parsers for the ``ingestion:`` and ``extraction:`` blocks of a profile.

Each parser validates one YAML sub-block and returns plain values.
Unknown keys and unknown enum values fail loudly — the house pattern:
never a silent fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError

# Mirrors extraction.ml_backend.EXTRACTION_MODES (kept literal so profiles
# never imports extraction; test_profiles pins the two in lockstep).
PROFILE_EXTRACTION_MODES: frozenset[str] = frozenset({"zero_shot", "few_shot", "customized"})
KNOWN_INGESTION_KEYS: frozenset[str] = frozenset({"strategies", "default"})
KNOWN_EXTRACTION_KEYS: frozenset[str] = frozenset({"mode"})
KNOWN_CODER_KEYS: frozenset[str] = frozenset({"prompt", "prompt_file"})


def parse_ingestion(raw: Any, name: str) -> tuple[dict[str, str], str | None]:
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        raise ValidationError(
            f"Profile {name!r} ingestion must be a mapping.",
            remediation="Use 'strategies' (source_type to strategy) and optional 'default'.",
        )
    unknown = sorted(set(raw) - KNOWN_INGESTION_KEYS)
    if unknown:
        raise ValidationError(
            f"Profile {name!r} ingestion has unknown keys: {', '.join(unknown)}.",
            remediation=f"Allowed keys: {', '.join(sorted(KNOWN_INGESTION_KEYS))}.",
        )
    raw_strategies = raw.get("strategies", {})
    if not isinstance(raw_strategies, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw_strategies.items()
    ):
        raise ValidationError(
            f"Profile {name!r} ingestion.strategies must map source types to strategy names.",
            remediation="Example: strategies: {transcript: transcript}.",
        )
    default = raw.get("default")
    if default is not None and (not isinstance(default, str) or not default):
        raise ValidationError(
            f"Profile {name!r} ingestion.default must be a strategy name.",
            remediation="Example: default: transcript.",
        )
    return dict(raw_strategies), default


def parse_extraction(raw: Any, name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValidationError(
            f"Profile {name!r} extraction must be a mapping.",
            remediation="Use 'mode: zero_shot | few_shot | customized'.",
        )
    unknown = sorted(set(raw) - KNOWN_EXTRACTION_KEYS)
    if unknown:
        raise ValidationError(
            f"Profile {name!r} extraction has unknown keys: {', '.join(unknown)}.",
            remediation=f"Allowed keys: {', '.join(sorted(KNOWN_EXTRACTION_KEYS))}.",
        )
    mode = raw.get("mode")
    if mode is not None and mode not in PROFILE_EXTRACTION_MODES:
        raise ValidationError(
            f"Profile {name!r} has unknown extraction mode {mode!r}.",
            remediation=f"Use one of: {', '.join(sorted(PROFILE_EXTRACTION_MODES))}.",
        )
    return mode if isinstance(mode, str) else None


@dataclass(frozen=True)
class CoderPromptSpec:
    """The coder prompt block: inline text or a file in the profiles dir.

    Exactly one of ``prompt`` (the Jinja2 template text) and
    ``prompt_file`` (a file name under the profiles directory) is set.
    The text is not compiled here; parsing happens through
    ``coding.prompt_templates`` at the validation gate and at load time.
    """

    prompt: str | None = None
    prompt_file: str | None = None


def parse_coder(raw: Any, name: str) -> CoderPromptSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValidationError(
            f"Profile {name!r} coder must be a mapping.",
            remediation="Use 'prompt:' with the template text, or 'prompt_file:' with a file name.",
        )
    unknown = sorted(set(raw) - KNOWN_CODER_KEYS)
    if unknown:
        raise ValidationError(
            f"Profile {name!r} coder has unknown keys: {', '.join(unknown)}.",
            remediation=f"Allowed keys: {', '.join(sorted(KNOWN_CODER_KEYS))}.",
        )
    prompt = raw.get("prompt")
    prompt_file = raw.get("prompt_file")
    if (prompt is None) == (prompt_file is None):
        raise ValidationError(
            f"Profile {name!r} coder needs exactly one of 'prompt' or 'prompt_file'.",
            remediation="Set 'prompt:' with the text, or 'prompt_file:' with a file name.",
        )
    if prompt is not None and (not isinstance(prompt, str) or not prompt.strip()):
        raise ValidationError(
            f"Profile {name!r} coder.prompt must be a non-empty string.",
            remediation="Write the Jinja2 template text on the 'prompt:' line.",
        )
    if prompt_file is not None and (not isinstance(prompt_file, str) or not prompt_file):
        raise ValidationError(
            f"Profile {name!r} coder.prompt_file must be a file name.",
            remediation="Point prompt_file at a text file in the profiles directory.",
        )
    return CoderPromptSpec(prompt=prompt, prompt_file=prompt_file)
