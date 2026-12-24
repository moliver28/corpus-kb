"""Seeded-error pack: taxonomy, creation contract, and estimator defaults.

Loaded from ``src/corpus_kb/config/seeded_errors.yaml``. The pack is the
single source of truth for the 12 error types, the creation contract text,
the named verification gates, and the estimator defaults. No RNG lives here:
the engine (``seeded_errors.py``) owns seeds, rates, sampling, and retries.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

import yaml

from corpus_kb.errors import ConfigError

DEFAULT_PACK_PATH: Final[Path] = (
    Path(__file__).resolve().parent.parent / "config" / "seeded_errors.yaml"
)

# The pack schema version this engine reads. A pack written by a different
# schema version fails the load, so field drift fails loud and early.
PACK_FORMAT_VERSION: Final[str] = "1.0.0"

# The unit field each error family edits. Keyed by family name from the pack.
FAMILY_FIELD: Final[dict[str, str]] = {
    "turn_text": "text",
    "classification_decision": "text",
    "speaker_label": "speaker_role",
    "evidence_quote": "evidence_quote",
    "codebook_definition": "text",
}

VALID_FAMILIES: Final[frozenset[str]] = frozenset(FAMILY_FIELD)
VALID_OPS: Final[frozenset[str]] = frozenset(
    {"replace_span", "delete_span", "insert_span", "set_field"}
)

# Speaker-role vocabulary (matches speaker_roles.classify_role outputs).
VALID_ROLES: Final[frozenset[str]] = frozenset({"moderator", "participant", "observer", "unknown"})

# The named verification gates this engine implements. A pack type may list
# only these names; an unknown name fails the pack load, so the YAML can
# never promise a check the harness does not run.
IMPLEMENTED_GATES: Final[frozenset[str]] = frozenset(
    {
        "span_diff_exact",
        "substring_before",
        "nonempty_after",
        "quote_not_found",
        "quote_only_in_context",
        "ambiguous_span_count",
        "role_value_change",
        "registry_row_diff",
    }
)


@dataclass(frozen=True)
class SeededErrorType:
    """One seeded error type from the pack."""

    id: str
    name: str
    family: str
    op: str
    applies_to: frozenset[str]
    definition: str
    example_before: str
    example_after: str
    creation_instruction: str
    verification: tuple[str, ...]

    def applies_to_data_type(self, data_type: str) -> bool:
        """Whether the type is eligible for one corpus data type."""
        return data_type in self.applies_to


@dataclass(frozen=True)
class SeededErrorPack:
    """The parsed seeded-error pack (one YAML file).

    The pack schema version is a load-time guard, not runtime data: a pack
    written by a different schema version fails ``load_pack`` outright.
    """

    preamble: str
    output_contract: str
    refusal_rule: str
    creation_retries: int
    contamination_ceiling: float
    mix_weights: dict[str, float]
    types: dict[str, SeededErrorType]


def types_for_data_type(pack: SeededErrorPack, data_type: str) -> list[SeededErrorType]:
    """Pack types eligible for one data type, sorted by type id."""
    return sorted(
        (t for t in pack.types.values() if t.applies_to_data_type(data_type)),
        key=lambda t: t.id,
    )


def _require_str(block: dict[str, object], key: str, where: str) -> str:
    value = block.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: '{key}' must be a non-empty string.")
    return value


def _parse_type(raw: object, index: int) -> SeededErrorType:
    where = f"error_types[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a mapping.")
    type_id = _require_str(raw, "id", where)
    family = _require_str(raw, "family", where)
    op = _require_str(raw, "op", where)
    if family not in VALID_FAMILIES:
        raise ConfigError(f"{where} ({type_id}): unknown family '{family}'.")
    if op not in VALID_OPS:
        raise ConfigError(f"{where} ({type_id}): unknown op '{op}'.")
    applies = raw.get("applies_to")
    if not isinstance(applies, list) or not applies:
        raise ConfigError(f"{where} ({type_id}): 'applies_to' must be a non-empty list.")
    verification = raw.get("verification")
    if not isinstance(verification, list) or not verification:
        raise ConfigError(f"{where} ({type_id}): 'verification' must be a non-empty list.")
    unknown = sorted(str(v) for v in verification if str(v) not in IMPLEMENTED_GATES)
    if unknown:
        raise ConfigError(f"{where} ({type_id}): gates not implemented: {', '.join(unknown)}.")
    example = raw.get("example")
    if not isinstance(example, dict):
        raise ConfigError(f"{where} ({type_id}): 'example' must be a mapping.")
    return SeededErrorType(
        id=type_id,
        name=_require_str(raw, "name", where),
        family=family,
        op=op,
        applies_to=frozenset(str(v) for v in applies),
        definition=_require_str(raw, "definition", where),
        example_before=_require_str(example, "before", where),
        example_after=_require_str(example, "after", where),
        creation_instruction=_require_str(raw, "creation_instruction", where),
        verification=tuple(str(v) for v in verification),
    )


def _parse_contract(contract: dict[str, object]) -> tuple[str, str, str]:
    """Read the three creation-contract texts."""
    return (
        _require_str(contract, "preamble", "creation_contract"),
        _require_str(contract, "output_contract", "creation_contract"),
        _require_str(contract, "refusal_rule", "creation_contract"),
    )


def _parse_defaults(defaults: dict[str, object]) -> tuple[int, float]:
    """Read the two estimator defaults the engine enforces."""
    retries = defaults.get("creation_retries")
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        raise ConfigError("estimator_defaults.creation_retries must be an integer >= 0.")
    ceiling = defaults.get("contamination_ceiling")
    if not isinstance(ceiling, (int, float)) or isinstance(ceiling, bool):
        raise ConfigError("estimator_defaults.contamination_ceiling must be a number.")
    if not 0 < float(ceiling) <= 1:
        raise ConfigError("estimator_defaults.contamination_ceiling must be in (0, 1].")
    return retries, float(ceiling)


def _parse_types(raw_types: object) -> dict[str, SeededErrorType]:
    """Parse and index the error types; duplicate ids fail the load."""
    if not isinstance(raw_types, list) or not raw_types:
        raise ConfigError("Seeded-error pack needs a non-empty 'error_types' list.")
    types: dict[str, SeededErrorType] = {}
    for index, item in enumerate(raw_types):
        parsed = _parse_type(item, index)
        if parsed.id in types:
            raise ConfigError(f"error_types: duplicate id '{parsed.id}'.")
        types[parsed.id] = parsed
    return types


def _parse_weights(raw_weights: object, types: dict[str, SeededErrorType]) -> dict[str, float]:
    """Parse mix weights; every key must name a parsed type."""
    if not isinstance(raw_weights, dict) or not raw_weights:
        raise ConfigError("Seeded-error pack needs a non-empty 'mix_weights' mapping.")
    weights: dict[str, float] = {}
    for key, value in raw_weights.items():
        if key not in types:
            raise ConfigError(f"mix_weights: unknown type id '{key}'.")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ConfigError(f"mix_weights['{key}'] must be a number.")
        weights[key] = float(value)
    return weights


def load_pack(path: Path | None = None) -> SeededErrorPack:
    """Load and validate the seeded-error pack.

    Args:
        path: Optional path to a pack YAML file. Defaults to the packaged
            pack at ``config/seeded_errors.yaml``.

    Raises:
        ConfigError: The file is missing or a required field is wrong.
    """
    pack_path = path or DEFAULT_PACK_PATH
    if not pack_path.is_file():
        raise ConfigError(f"Seeded-error pack not found: {pack_path}")
    raw = yaml.safe_load(pack_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError(f"Seeded-error pack {pack_path} must be a YAML mapping.")
    version = _require_str(raw, "format_version", "pack")
    if version != PACK_FORMAT_VERSION:
        raise ConfigError(
            f"Seeded-error pack format_version '{version}' is not supported. "
            f"This engine reads {PACK_FORMAT_VERSION}."
        )
    contract = raw.get("creation_contract")
    if not isinstance(contract, dict):
        raise ConfigError("Seeded-error pack needs a 'creation_contract' mapping.")
    defaults = raw.get("estimator_defaults")
    if not isinstance(defaults, dict):
        raise ConfigError("Seeded-error pack needs an 'estimator_defaults' mapping.")
    retries, ceiling = _parse_defaults(defaults)
    types = _parse_types(raw.get("error_types"))
    preamble, output_contract, refusal_rule = _parse_contract(contract)
    return SeededErrorPack(
        preamble=preamble,
        output_contract=output_contract,
        refusal_rule=refusal_rule,
        creation_retries=retries,
        contamination_ceiling=ceiling,
        mix_weights=_parse_weights(raw.get("mix_weights"), types),
        types=types,
    )
