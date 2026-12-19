"""The model-lane keep-alive config leaf (issue #810): typed reader.

Stdlib only (the house rule for settings modules): the PyYAML-only
validate job loads this module without ``corpus_kb`` importable. The
resolution that consults the probe binding lives in
``rag/keep_alive.py``; this module owns the leaf's default, the key
name, and the pure config read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: The typed defaults this module owns — the CONTENTS of the
#: ``model_runtime`` section (config.py mounts them; the lockstep gate
#: pins the packaged yaml to them).
MODEL_RUNTIME_CONFIG_DEFAULTS: dict[str, object] = {"keep_alive": None}

#: The config leaf this module reads (also the parity matrix's grep token).
KEEP_ALIVE_CONFIG_KEY = "model_runtime.keep_alive"


def keep_alive_from_config(config: Mapping[str, Any] | None) -> str | None:
    """The explicit config override; ``None`` when unset or blank."""
    if not isinstance(config, Mapping):
        return None
    section = config.get("model_runtime")
    if not isinstance(section, Mapping):
        return None
    value = section.get("keep_alive")
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
