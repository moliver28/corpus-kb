"""Bounded YAML loading for config and profile files.

Config and profile inputs are operator-controlled files. A security
stress test found that deep nesting raised an untyped RecursionError,
multi-megabyte documents were parsed with no cap, and YAML aliases
made the config copy path hang. This loader bounds size and depth and
refuses aliases, so every failure is a typed corpus error.
"""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import yaml

from corpus_kb.errors import CorpusError

MAX_YAML_BYTES = 1024 * 1024
MAX_YAML_DEPTH = 64

_ErrorT = TypeVar("_ErrorT", bound=CorpusError)


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses alias events (billion-laughs guard)."""

    def compose_node(self, parent: yaml.Node | None, index: int) -> yaml.Node | None:
        if isinstance(self.peek_event(), yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed.")
        return super().compose_node(parent, index)


def _check_depth(document: object, path: Path, error_cls: type[_ErrorT]) -> None:
    """Walk the parsed tree and refuse nesting past the depth cap."""
    stack: list[tuple[object, int]] = [(document, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_YAML_DEPTH:
            raise error_cls(
                f"YAML file {path.name} nests deeper than the {MAX_YAML_DEPTH}-level limit.",
                remediation="Flatten the YAML document.",
            )
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)


def load_yaml_document(path: Path, error_cls: type[_ErrorT]) -> object:
    """Parse one bounded YAML file; unsafe input raises ``error_cls``."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise error_cls(
            f"YAML file {path.name} could not be read.",
            remediation="Check the file path and permissions.",
        ) from exc
    if size > MAX_YAML_BYTES:
        raise error_cls(
            f"YAML file {path.name} is larger than the 1 MiB limit.",
            remediation="Keep config and profile YAML files under 1 MiB.",
        )
    try:
        text = path.read_text(encoding="utf-8")
        document = yaml.load(text, Loader=_NoAliasLoader)
    except RecursionError as exc:
        raise error_cls(
            f"YAML file {path.name} nests deeper than the {MAX_YAML_DEPTH}-level limit.",
            remediation="Flatten the YAML document.",
        ) from exc
    except yaml.YAMLError as exc:
        uses_alias = "alias" in str(exc).lower()
        message = (
            f"YAML file {path.name} uses aliases. Keep the file inline."
            if uses_alias
            else f"YAML file {path.name} is not a valid YAML mapping."
        )
        raise error_cls(
            message,
            remediation="Fix the YAML syntax and remove aliases and deep nesting.",
        ) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise error_cls(
            f"YAML file {path.name} is not a valid bounded mapping.",
            remediation="Fix the YAML syntax and remove aliases and deep nesting.",
        ) from exc
    _check_depth(document, path, error_cls)
    return document
