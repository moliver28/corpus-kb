"""The model-lane keep-alive resolver (issue #810).

Ollama unloads a model after its idle window (about 5 minutes by
default); the next call then pays the full cold load (measured: the
model-lane ready wall was 11.25 s). Wave 1 hardcoded one value on the
embed lane; the ping and rerank paths still send nothing, so background
pings never hold the lane warm.

ONE operation, one handler: this module is the only place that turns
config plus the probe's ``model_runtime`` binding into the
``keep_alive`` value a call sends. Resolution order:

1. An explicit ``model_runtime.keep_alive`` config value (the operator's
   override; a blank or unset leaf defers).
2. The probe binding's measured ``chosen`` value (a machine-relative
   memory-vs-latency trial; a binding that chose the idle unload or was
   never measured defers).
3. The lane default — what the path shipped before this program (the
   embed lane's constant; omit for the paths that never sent it). With
   no config and no measured binding every request body stays byte for
   byte what it was (the D-rule: nothing unmeasured ships as default).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from corpus_kb.rag.keep_alive_settings import keep_alive_from_config, resolve_model_runtime_binding


def resolve_keep_alive(config: Mapping[str, Any] | None, lane_default: str | None) -> str | None:
    """The keep-alive value one Ollama call sends (never raises).

    ``lane_default`` is what the calling path shipped before this
    program; ``None`` means omit the field entirely. A failure reading
    config or the binding artifacts returns the lane default — an
    advisory value never fails a call.
    """
    try:
        override = keep_alive_from_config(config)
        if override is not None:
            return override
        binding = resolve_model_runtime_binding()
        if binding.keep_alive is not None:
            return binding.keep_alive
    except Exception:  # pragma: no cover - defensive: the resolvers never raise
        return lane_default
    return lane_default
