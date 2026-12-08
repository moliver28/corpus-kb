"""The service and native-lib capability rows (design section 5).

Services the user starts (Ollama, Docker, llama-server, the live
corpus-kb server) and the probe-only native-lib rows. Every provision
here is a note: the table never starts a process the user did not
start (Law 3, L8).
"""

from __future__ import annotations

from corpus_kb.registry.capabilities import probes, probes_system
from corpus_kb.registry.capabilities.base import (
    KIND_EXTENSION,
    KIND_NATIVE_LIB,
    KIND_SERVICE,
    Row,
    note_provision,
    to_thread_provision,
)
from corpus_kb.registry.capabilities.row_provisions import torch_install_result


def build_rows() -> tuple[Row, ...]:
    """The service and native-lib rows, in the pinned order."""
    return (
        Row(
            id="ollama-server",
            kind=KIND_SERVICE,
            probe=probes.probe_ollama_server,
            provision=note_provision("Start Ollama, then run: corpus-kb models pull embedding"),
            reuse="the shared embedder client talks to it",
            trigger="first-use:rag.embedder",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="install Ollama, then start it: ollama serve",
        ),
        Row(
            id="plugin-engine",
            kind=KIND_EXTENSION,
            probe=probes_system.probe_plugin_engine,
            provision=note_provision("the plugin CLI installs the engine: see docs/PLUGIN.md"),
            reuse="the plugin CLI runs the engine from that tree",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="run the plugin engine install (docs/PLUGIN.md)",
        ),
        Row(
            id="libmagic",
            kind=KIND_NATIVE_LIB,
            probe=probes.probe_libmagic,
            provision=note_provision("install the libmagic native package for your platform"),
            reuse="the partitioner reads file types through it",
            trigger="first-use:partitioning",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="the dev extra python-magic-bin carries it on Windows",
        ),
        Row(
            id="gpu",
            kind=KIND_NATIVE_LIB,
            probe=probes.probe_gpu,
            provision=note_provision("the GPU row is probe-only; nothing to install"),
            reuse="torch and the OCR stack see it through their own stacks",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="probe only (the design names it probe-only)",
        ),
        Row(
            id="torch",
            kind=KIND_NATIVE_LIB,
            probe=probes.probe_torch,
            provision=to_thread_provision(torch_install_result),
            reuse="the ml, ocr-vl, quality, and setfit stacks import it",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="it arrives with [ml], [ocr-vl], [quality], or [setfit]",
        ),
        Row(
            id="docker-compose",
            kind=KIND_SERVICE,
            probe=probes_system.probe_docker_compose,
            provision=note_provision("install Docker with compose; the Postgres path needs it"),
            reuse="the Postgres stack runs through it",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="needed only for the Postgres path",
        ),
        Row(
            id="cosign",
            kind=KIND_NATIVE_LIB,
            probe=lambda ctx: probes_system.probe_binary(ctx, "cosign"),
            provision=note_provision("install cosign to verify the Postgres image signature"),
            reuse="setup verifies the image signature with it",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="optional; setup skips verification without it",
        ),
        Row(
            id="llama-server",
            kind=KIND_SERVICE,
            probe=lambda ctx: probes_system.probe_binary(ctx, "llama-server"),
            provision=note_provision(
                "serve a reranker GGUF with llama-server; Ollama cannot rerank"
            ),
            reuse="the reranker client talks to it",
            trigger="first-use:rag.reranker",
            owner="F1",
            ollama_class="rerank",
            needs_vectors=None,
            hint="only when reranking points at a llama-server URL",
        ),
        Row(
            id="browser-tab",
            kind=KIND_SERVICE,
            probe=probes_system.probe_browser_tab,
            provision=note_provision(
                "corpus-kb start opens it; set CORPUS_KB_UI_OPEN=0 to keep it closed"
            ),
            reuse="start opens the tab once (decision E8)",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="opened by corpus-kb start",
        ),
        Row(
            id="live-server",
            kind=KIND_SERVICE,
            probe=probes_system.probe_live_server,
            provision=note_provision("run: corpus-kb start"),
            reuse="CLI and MCP route to it (F3)",
            trigger="first-use:api",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="run: corpus-kb start",
        ),
        Row(
            id="launchd-daemon",
            kind=KIND_SERVICE,
            probe=probes_system.probe_launchd_daemon,
            provision=note_provision(
                "the table never installs a daemon; scripts/install-daemon.sh is manual"
            ),
            reuse="launchd keeps the HTTP server alive (L8: user-started only)",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="optional; run scripts/install-daemon.sh yourself",
        ),
    )


__all__ = ["build_rows"]
