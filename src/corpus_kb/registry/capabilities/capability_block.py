"""The runtime capability block (degraded program W4-2).

ONE builder over the capability table's own probes; three thin surfaces
read it: ``doctor --json``, ``/api/doctor`` and the MCP doctor tool (the
route and the tool share the one snapshot envelope). The block shape is
pinned:

    {"ollama": {"reachable": bool, "classes": {"embed": bool,
                "generate": bool, "rerank": bool}}, "generated_at": <iso8601>}

``reachable`` rides the Ollama server row's tags probe. ``embed`` and
``generate`` ride the configured embedding and chat model rows. ``rerank``
rides the llama-server row, because Ollama cannot rerank. The builder
never raises: a probe that fails answers ``missing`` inside the table, so
a dead service answers all-False classes, never an exception.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from corpus_kb.registry.capabilities.base import (
    MISSING,
    PRESENT,
    ProbeContext,
)

__all__ = ["capability_block"]


def _configured_model(config: dict[str, Any], section: str) -> str:
    """The configured model tag for one config section, or ``""``."""
    block = config.get(section)
    if not isinstance(block, dict):
        return ""
    model = block.get("model")
    return model if isinstance(model, str) else ""


async def capability_block(
    config: dict[str, Any], conn_str: str = "", ollama_ok: bool | None = None
) -> dict[str, object]:
    """The pinned runtime block for one deployment (probes on every call).

    The builder holds no cache: each call re-probes, so a doctor run
    answers with the state it saw, not a stale snapshot. ``ollama_ok``
    rides the caller's own doctor answer (the same
    ``ProbeContext.ollama_ok`` rule): ``None`` means the builder probes
    it itself; otherwise the answer seeds the context. The probes are
    the table's own, so a machine report can never disagree with
    ``corpus-kb doctor`` on the same host.
    """
    from corpus_kb.registry.capabilities import probes

    context = ProbeContext(
        config=cast("dict[str, object]", config), conn_str=conn_str, ollama_ok=ollama_ok
    )
    reachable = await probes.probe_ollama_server(context) == PRESENT
    embed = await probes.probe_ollama_model(context, _configured_model(config, "embedding"))
    generate = await probes.probe_ollama_model(context, _configured_model(config, "llm"))
    rerank = await probes_system_probe(context)
    return {
        "ollama": {
            "reachable": reachable,
            "classes": {
                "embed": embed == PRESENT,
                "generate": generate == PRESENT,
                "rerank": rerank,
                # Pin the key set: a missing or stray class key is drift.
            },
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }


async def probes_system_probe(context: ProbeContext) -> bool:
    """The llama-server row probe (rerank rides llama-server, not Ollama)."""
    from corpus_kb.registry.capabilities import probes_system

    return await probes_system.probe_binary(context, "llama-server") != MISSING
