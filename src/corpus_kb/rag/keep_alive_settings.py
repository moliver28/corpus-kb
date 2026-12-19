"""The model-lane keep-alive readers (issue #810): typed, stdlib only.

Stdlib only (the house rule for settings modules): the PyYAML-only
validate job and the kernel-bindings gate both load this module without
``corpus_kb`` importable. This module owns the config leaf's default,
the key name, the pure config read, and the ``model_runtime`` probe
binding reader (the layering law bans ``rag -> kernels`` paths that
reach storage, so the reader lives beside its only consumer, not in
``kernels/bindings_reader.py``). The resolution order that turns config
plus the binding into one value lives in ``rag/keep_alive.py``.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The typed defaults this module owns — the CONTENTS of the
#: ``model_runtime`` section (config.py mounts them; the lockstep gate
#: pins the packaged yaml to them).
MODEL_RUNTIME_CONFIG_DEFAULTS: dict[str, object] = {"keep_alive": None}

#: The config leaf this module reads (also the parity matrix's grep token).
KEEP_ALIVE_CONFIG_KEY = "model_runtime.keep_alive"

#: The probe artifacts' schema version this reader accepts. The gate
#: script asserts this equals the other readers' and the probe writer's.
PROBE_SCHEMA_VERSION = 1

#: The probe artifact directory (the probe's DEFAULT_OUT_DIR).
PROBE_DIR = Path.home() / ".corpus-kb" / "probe"

#: The artifact file names (the gate pins these to the kernel reader's).
MACHINE_FILE = "machine.json"
BINDINGS_FILE = "kernel_bindings.json"

#: The model-lane family this reader binds (the probe writes it).
MODEL_RUNTIME_FAMILY = "model_runtime"

#: The binding cache: one entry per probe directory, 60 seconds.
_cache: dict[str, tuple[float, ModelRuntimeBinding]] = {}
CACHE_SECONDS = 60.0


@dataclass(frozen=True)
class ModelRuntimeBinding:
    """The model-lane binding: a keep-alive value, or ``None`` = omit.

    ``keep_alive`` rides every embed/query/rerank request body when it
    names a duration; ``None`` means the request body stays exactly as
    the lane shipped it (today's behavior, byte for byte).
    """

    keep_alive: str | None
    source: str
    note: str | None = None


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


def resolve_model_runtime_binding(probe_dir: Path | None = None) -> ModelRuntimeBinding:
    """The model-lane keep-alive binding, ``None`` (omit) on any drift.

    The probe's measured trial records ``chosen`` (an Ollama keep-alive
    duration such as ``"30m"``) with ``decided_by``; a default or
    absent row keeps today's lane behavior. Same never-raises contract
    as the kernel reader.
    """
    directory = probe_dir or PROBE_DIR
    cached = _cache.get(str(directory))
    now = time.monotonic()
    if cached is not None and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    try:
        binding = _resolve_model_runtime(directory)
    except Exception as exc:
        logger.debug("Model-runtime binding re-derived to the lane default: %s", exc)
        binding = ModelRuntimeBinding(
            keep_alive=None, source="default", note="The binding files were unreadable."
        )
    _cache[str(directory)] = (now, binding)
    return binding


def forget_bindings() -> None:
    """Clear the binding cache (tests and a fresh probe run use it)."""
    _cache.clear()


def _validated_pair(directory: Path) -> dict[str, object] | None:
    """The bindings mapping when the artifact pair validates, else None.

    Every drift shape (a stale schema on either file, a fingerprint
    mismatch) returns ``None``; the caller turns that into the lane
    default. The gate pins these file names and the schema version to
    the kernel reader's, so the two readers cannot drift apart.
    """
    machine = json.loads((directory / MACHINE_FILE).read_text(encoding="utf-8"))
    bindings = json.loads((directory / BINDINGS_FILE).read_text(encoding="utf-8"))
    if (
        int(machine.get("schema_version", 0)) != PROBE_SCHEMA_VERSION
    ):  # pragma: no cover - drift shapes pinned by the kernel-bindings gate
        return None  # pragma: no cover
    if (
        int(bindings.get("schema_version", 0)) != PROBE_SCHEMA_VERSION
    ):  # pragma: no cover - drift shapes pinned by the kernel-bindings gate
        return None  # pragma: no cover
    fingerprint = machine.get("fingerprint")
    recorded_id = ""
    if isinstance(fingerprint, dict):
        recorded_id = str(fingerprint.get("id", ""))
    if not recorded_id or recorded_id != str(
        bindings.get("fingerprint_id", "")
    ):  # pragma: no cover - drift shapes pinned by the kernel-bindings gate
        return None  # pragma: no cover
    families = bindings.get("bindings", {})
    return families if isinstance(families, dict) else None


def _resolve_model_runtime(directory: Path) -> ModelRuntimeBinding:
    families = _validated_pair(directory)
    if families is None:  # pragma: no cover - drift shapes pinned by the kernel-bindings gate
        return _lane_default("The probe artifacts are missing, stale, or mismatched.")
    family = families.get(MODEL_RUNTIME_FAMILY)
    if not isinstance(
        family, dict
    ):  # pragma: no cover - drift shapes pinned by the kernel-bindings gate
        return _lane_default("No recorded model_runtime binding; the lane default holds.")
    if str(family.get("decided_by", "")) != "measured":
        return _lane_default("No measured model-runtime trial; the lane default holds.")
    chosen = family.get("chosen")
    if isinstance(chosen, str) and chosen not in ("", "cold", "default", "omit"):
        return ModelRuntimeBinding(keep_alive=chosen, source="recorded")
    return ModelRuntimeBinding(
        keep_alive=None,
        source="recorded",
        note="The measured trial chose the idle unload; no keep_alive is sent.",
    )


def _lane_default(note: str) -> ModelRuntimeBinding:
    """The lane-default answer every drift path returns: omit."""
    return ModelRuntimeBinding(keep_alive=None, source="default", note=note)
