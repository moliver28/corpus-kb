"""The kernel-binding reader: recorded wins in, default binding on drift.

The runtime reads ``kernel_bindings.json`` (what the install probe's
resolver decided) and ``machine.json`` (the facts it decided on). The
contract this module pins — and the ``poe kernel-bindings`` gate
fixtures prove — is: a missing, stale, mismatched, or malformed pair
RE-DERIVES to the default binding and never fails. A machine whose probe
result is old or absent still runs (the design §4 fallback: every
kernel's default binding is the numpy/SQL one).

The reader carries its own schema constant and file names; the gate
script pins them against the probe writer's constants so the two sides
cannot drift apart silently. Stdlib only: the gate loads this file
straight from its path without the package installed.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: The probe artifacts' schema version this reader accepts. The gate
#: script asserts this equals ``_setup.probe.writers.PROBE_SCHEMA_VERSION``.
PROBE_SCHEMA_VERSION = 1

#: The probe artifact directory (the probe's DEFAULT_OUT_DIR).
PROBE_DIR = Path.home() / ".corpus-kb" / "probe"

MACHINE_FILE = "machine.json"
BINDINGS_FILE = "kernel_bindings.json"

#: The kernel family this program binds; later waves add more.
VECTOR_SCAN_FAMILY = "vector_scan"

#: The model-lane family (Wave 5b, issue #810): the keep-alive binding.
MODEL_RUNTIME_FAMILY = "model_runtime"

#: Variants the runtime executes beyond the BLAS default. A recorded
#: variant outside this set re-derives to the default, so an old runtime
#: stays safe on new bindings.
KNOWN_VARIANTS: dict[str, frozenset[str]] = {
    VECTOR_SCAN_FAMILY: frozenset({"numba_int8_avx2", "vram_int8_fused"}),
}


@dataclass(frozen=True)
class KernelBinding:
    """One resolved binding with its honest provenance."""

    variant: str
    source: str
    note: str | None = None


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


def resolve_vector_scan_binding(probe_dir: Path | None = None) -> KernelBinding:
    """The vector-scan binding for this machine, defaulting on any drift.

    ``source`` is ``recorded`` when a valid probe pair named the variant
    and ``default`` otherwise (missing files, a stale ``schema_version``
    on either artifact, a fingerprint mismatch, an unknown variant, or
    malformed JSON). This call never raises. The probe files change only
    at setup, so a short cache keeps repeated calls off the disk.
    """
    directory = probe_dir or PROBE_DIR
    key = ("vector_scan", str(directory))
    cached = _cache.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    try:
        binding = _resolve_vector_scan(directory)
    except Exception as exc:
        logger.debug("Kernel bindings re-derived to the default: %s", exc)
        binding = KernelBinding(
            variant="default", source="default", note="The binding files were unreadable."
        )
    _cache[key] = (now, binding)
    return binding


def resolve_model_runtime_binding(probe_dir: Path | None = None) -> ModelRuntimeBinding:
    """The model-lane keep-alive binding, ``None`` (omit) on any drift.

    The probe's measured trial records ``chosen`` (an Ollama keep-alive
    duration such as ``"30m"``) with ``decided_by``; a default or
    absent row keeps today's lane behavior. Same never-raises contract
    as the vector-scan resolver.
    """
    directory = probe_dir or PROBE_DIR
    key = ("model_runtime", str(directory))
    cached = _cache.get(key)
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
    _cache[key] = (now, binding)
    return binding


#: The binding cache: one entry per (family, probe directory), 60 seconds.
_cache: dict[tuple[str, str], tuple[float, object]] = {}
CACHE_SECONDS = 60.0


def forget_bindings() -> None:
    """Clear the binding cache (tests and a fresh probe run use it)."""
    _cache.clear()


def _validated_bindings(directory: Path) -> dict[str, object] | None:
    """The bindings mapping when the artifact pair validates, else None.

    Every drift shape (a stale schema on either file, a fingerprint
    mismatch) returns ``None``; the callers turn that into their
    per-family default.
    """
    machine = json.loads((directory / MACHINE_FILE).read_text(encoding="utf-8"))
    bindings = json.loads((directory / BINDINGS_FILE).read_text(encoding="utf-8"))
    if int(machine.get("schema_version", 0)) != PROBE_SCHEMA_VERSION:
        return None
    if int(bindings.get("schema_version", 0)) != PROBE_SCHEMA_VERSION:
        return None
    fingerprint = machine.get("fingerprint")
    recorded_id = ""
    if isinstance(fingerprint, dict):
        recorded_id = str(fingerprint.get("id", ""))
    if not recorded_id or recorded_id != str(bindings.get("fingerprint_id", "")):
        return None
    families = bindings.get("bindings", {})
    return families if isinstance(families, dict) else None


def _resolve_vector_scan(directory: Path) -> KernelBinding:
    families = _validated_bindings(directory)
    if families is None:
        return _rederived("The probe artifacts are missing, stale, or mismatched.")
    family = families.get(VECTOR_SCAN_FAMILY)
    if not isinstance(family, dict):
        return _rederived("No recorded vector_scan binding; the default stands.")
    variant = str(family.get("chosen", "default"))
    if variant in ("default", "blas_float32"):
        return KernelBinding(variant="blas_float32", source="recorded")
    if variant in KNOWN_VARIANTS.get(VECTOR_SCAN_FAMILY, frozenset()):
        return KernelBinding(variant=variant, source="recorded")
    return _rederived(f"The recorded variant {variant!r} is unknown; the default stands.")


def _resolve_model_runtime(directory: Path) -> ModelRuntimeBinding:
    families = _validated_bindings(directory)
    if families is None:
        return _lane_default("The probe artifacts are missing, stale, or mismatched.")
    family = families.get(MODEL_RUNTIME_FAMILY)
    if not isinstance(family, dict):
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


def _rederived(note: str) -> KernelBinding:
    """The default answer every drift path returns."""
    return KernelBinding(variant="default", source="default", note=note)


def _lane_default(note: str) -> ModelRuntimeBinding:
    """The lane-default answer every drift path returns: omit."""
    return ModelRuntimeBinding(keep_alive=None, source="default", note=note)
