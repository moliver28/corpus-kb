"""Document-ingest embedder selection: late chunking with honest fallback.

:func:`select_ingest_embedder` implements the activation contract for the
DOCUMENT ingest pipeline (``run_pipeline -> embed_chunks``). Late chunking
activates IFF ALL of:

(a) ``embedding.late_chunking`` is true (default true — the intended
    default technique for document ingest, not an opt-in experiment),
(b) the optional ``latechunk`` extra is installed (sentence-transformers +
    transformers + torch), and
(c) ``embedding.model`` is a token-level-capable family (qwen3-embedding* —
    Ollama's endpoint serves pooled vectors only, so token states must come
    from the local HF stack).

Any failed condition degrades to the existing pooled embedder path with a
``note`` naming the concrete reason — never an exception for a missing
extra, never a silent downgrade. The RESEARCH pipeline is out of scope:
the G1 benchmark chose pooled embeddings there and that decision is
untouched.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import asyncpg

    from corpus_kb.storage.gateway import SqlGateway

from corpus_kb.install_layout import extra_install_command
from corpus_kb.rag.embedder import DEFAULT_EMBEDDING_DIMENSIONS, DEFAULT_EMBEDDING_MODEL, Embedder
from corpus_kb.rag.embedder_cache import EmbeddingCache
from corpus_kb.rag.embedder_factory import create_embedder
from corpus_kb.rag.embedders import is_latechunk_installed
from corpus_kb.rag.embedders.late_chunk import LateChunkEmbedder, LateChunkSpan
from corpus_kb.rag.embedders.late_chunk_models import late_chunk_dimensions

LATE_CHUNKING_MODE = "late-chunking"
POOLED_MODE = "pooled"

# The only token-level-capable embedding family today (Qwen3-Embedding).
TOKEN_LEVEL_MODEL_PREFIX = "qwen3-embedding"

SpansProvider = Callable[[str, list[tuple[int, int]]], list[LateChunkSpan]]
LateChunkFactory = Callable[[], LateChunkEmbedder]


@dataclass
class IngestEmbeddingPlan:
    """The embedding decision for one document-ingest run.

    ``mode`` is ``"late-chunking"`` only when every activation condition
    held; ``note`` is None on happy paths and otherwise names the exact
    reason late chunking was unavailable (surfaced to callers as
    ``result["embedding_note"]``). ``spans_provider`` is set only in late
    mode: a bound ``embed_document_chunks`` turning (document text, chunk
    char spans) into late-chunked vectors.
    """

    mode: str
    embedder: Embedder
    note: str | None = None
    spans_provider: SpansProvider | None = None


def late_chunking_requested(config: dict[str, Any]) -> bool:
    """Truthiness read of ``embedding.late_chunking`` (default True).

    Same semantics as the U32 matryoshka gate: a quoted "true" or 1 in a
    hand-edited YAML must request the feature, not slip past ``is True``.
    """
    embedding = config.get("embedding")
    if not isinstance(embedding, dict):
        return True
    return bool(embedding.get("late_chunking", True))


def _construct_late_chunk_embedder(
    embedding: dict[str, Any] | None = None,
    store: asyncpg.Pool | SqlGateway | None = None,
) -> LateChunkEmbedder:
    """Constructor seam — tests stub this instead of loading the HF stack.

    The late-chunk model IS ``embedding.model`` (one source of truth): the
    profile resolver derives the HF twin and the per-model window plan from
    it (W2-c). The HF stack load (AutoTokenizer + AutoModel) is
    seconds-to-minutes of work, so the built-in constructor memoizes ONE
    instance per (model, width, STORE SEAM) for the process: directory
    ingest calls select_ingest_embedder per document, and reloading per
    document would make the flagship batch workload the slowest path in
    the repo. The store seam rides the key by identity (``id(store)``), so
    a cache-less first selection never leaks into later live-pool
    selections and vice versa. The SQL embedding cache attaches in the
    late-chunking variant namespace when a SQL seam is available, so an
    unchanged document re-ingests from cache instead of re-running the
    forwards.
    """
    embedding = embedding or {}
    model = str(embedding.get("model", DEFAULT_EMBEDDING_MODEL))
    dims = int(embedding.get("dimensions", DEFAULT_EMBEDDING_DIMENSIONS) or 0)
    key = (model, dims, id(store))
    global _late_embedder_singletons
    embedder = _late_embedder_singletons.get(key)
    if embedder is None:
        cache = _late_chunk_cache(embedding, store)
        embedder = LateChunkEmbedder(model, cache=cache)
        _late_embedder_singletons[key] = embedder
    return embedder


def _late_chunk_cache(
    embedding: dict[str, Any], store: asyncpg.Pool | SqlGateway | None
) -> EmbeddingCache | None:
    """The late-chunking-variant SQL cache, or None without a SQL seam.

    Mirrors ``create_embedder``'s store handling: an asyncpg pool is wrapped
    into a gateway, a gateway passes through, and a missing seam disables
    the tier. The variant namespace keeps late-chunking rows disjoint from
    pooled rows (different vector spaces over the same texts).
    """
    if store is None:
        return None
    from corpus_kb.storage.gateway import as_gateway, is_gateway

    gateway = store if is_gateway(store) else as_gateway(store)
    model = str(embedding.get("model", DEFAULT_EMBEDDING_MODEL))
    dims = int(embedding.get("dimensions", DEFAULT_EMBEDDING_DIMENSIONS) or 0)
    return EmbeddingCache(gateway, model, dims, variant=LATE_CHUNKING_MODE)


_late_embedder_singletons: dict[tuple[str, int, int], LateChunkEmbedder] = {}


def _configured_width(embedding: dict[str, Any]) -> int:
    """The configured ``embedding.dimensions``, or -1 when mistyped.

    One coercion for BOTH width gates (the pre-construction prediction and
    the post-construction real-width check) so they cannot drift; -1 skips
    the gates for a non-int width (the mistyped-value contract).
    """
    raw = embedding.get("dimensions", DEFAULT_EMBEDDING_DIMENSIONS)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else -1


def _pooled_plan(
    config: dict[str, Any],
    pool: asyncpg.Pool | None,
    note: str | None = None,
) -> IngestEmbeddingPlan:
    """The pooled fallback plan; ``note`` names the reason when set."""
    return IngestEmbeddingPlan(
        mode=POOLED_MODE,
        embedder=cast("Embedder", create_embedder(config, pool)),
        note=note,
    )


def select_ingest_embedder(
    config: dict[str, Any],
    pool: asyncpg.Pool | None = None,
    late_chunk_factory: LateChunkFactory | None = None,
) -> IngestEmbeddingPlan:
    """Pick the document-ingest embedder per the activation contract.

    ``late_chunk_factory`` overrides the ``LateChunkEmbedder`` construction
    (test seam). A factory failure (e.g. the HF model cannot be fetched
    offline) is an honest pooled fallback with the reason in ``note`` —
    construction never raises out of this function.
    """
    if not late_chunking_requested(config):
        return _pooled_plan(config, pool)
    embedding = cast(dict[str, Any], config.get("embedding", {}))
    model = str(embedding.get("model", DEFAULT_EMBEDDING_MODEL))
    if not is_latechunk_installed():
        return _pooled_plan(
            config,
            pool,
            note=(
                "late_chunking requested but the latechunk extra is not installed. "
                f"Pooled fallback. Run: {extra_install_command('latechunk')}"
            ),
        )
    if not model.startswith(TOKEN_LEVEL_MODEL_PREFIX):
        return _pooled_plan(
            config,
            pool,
            note=(
                f"late_chunking requested but embedding model {model!r} is not a "
                f"token-level-capable family. Only {TOKEN_LEVEL_MODEL_PREFIX}* "
                "models qualify. Pooled fallback."
            ),
        )
    factory = (
        late_chunk_factory
        if late_chunk_factory is not None
        else (lambda: _construct_late_chunk_embedder(embedding, pool))
    )
    # Dimension gate BEFORE the constructor (F5(e), owner E5): the profile
    # table predicts the HF twin's output width, so a mismatched
    # embedding.dimensions refuses before the minutes-long weights download
    # — the old order loaded the model and then dropped it.
    configured_dims = _configured_width(embedding)
    predicted = late_chunk_dimensions(model)
    if predicted is not None and configured_dims > 0 and predicted != configured_dims:
        return _pooled_plan(
            config,
            pool,
            note=(
                f"late_chunking requested but model {model} outputs "
                f"{predicted}-dim vectors while embedding.dimensions is "
                f"{configured_dims}; pooled fallback (set embedding.dimensions to "
                f"{predicted} to activate late chunking)"
            ),
        )
    try:
        embedder = factory()
    except Exception as exc:
        return _pooled_plan(
            config,
            pool,
            note=(
                "late_chunking requested but LateChunkEmbedder failed to load "
                f"({type(exc).__name__}: {exc}). Pooled fallback."
            ),
        )
    # Dimension coherence: the activated embedder's real output width must
    # match embedding.dimensions — the configured value is what lands in the
    # vector store and the search corpus. A mismatch means ingest would write
    # wrong-width (or mislabeled) vectors; refuse with the remedy instead.
    configured_dims = _configured_width(embedding)
    if configured_dims > 0 and embedder.dimensions != configured_dims:
        return _pooled_plan(
            config,
            pool,
            note=(
                "late_chunking requested but the activated model outputs "
                f"{embedder.dimensions}-dim vectors while embedding.dimensions is "
                f"{configured_dims}; pooled fallback (set embedding.dimensions to "
                f"{embedder.dimensions} to activate late chunking)"
            ),
        )
    return IngestEmbeddingPlan(
        mode=LATE_CHUNKING_MODE,
        embedder=embedder,
        spans_provider=embedder.embed_document_chunks,
    )
