"""The model registry: every model the shipped config can need.

One declarative table (perf program W1-d). ``corpus-kb models list``
renders it with per-model installed state, RAM cost, and disk size, so
the 8-16 GB unified-memory budget stays visible before a pull, not
after. ``native_dims`` is the model's true embedding width (the
dimension guard in ``models use`` checks it against the live store
width). RAM cost is the steady-state resident estimate for the
documented hardware budget; VRAM/UMA share the same number on
unified-memory machines (Apple Silicon) and name the GPU budget
elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    """One known model: what it is, where it comes from, what it costs."""

    id: str
    kind: str  # embedding | llm | reranker | extraction | extra | model
    provider: str  # ollama | hf | extra
    target: str  # the provider's pull target (tag, repo id, or extra name)
    native_dims: int | None
    ram_gb: float
    disk_gb: float
    description: str
    # False marks a placeholder target: the upstream tag does not exist
    # yet, so ``models pull`` would fail today. ``models list`` prints
    # the marker; flip the field when upstream ships the tag.
    pullable: bool = True


REGISTRY: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="embedding",
        kind="embedding",
        provider="ollama",
        target="qwen3-embedding:4b",
        native_dims=2560,
        ram_gb=3.0,
        disk_gb=2.6,
        description="The shipped embedding model (halfvec(2560) schema width).",
    ),
    ModelSpec(
        id="llm",
        kind="llm",
        provider="ollama",
        target="qwen3:4b",
        native_dims=None,
        ram_gb=3.5,
        disk_gb=2.5,
        description="The judge/rewrite chat model for ask and contextualize.",
    ),
    ModelSpec(
        id="minimal-llm",
        kind="llm",
        provider="ollama",
        target="qwen3:0.6b",
        native_dims=None,
        ram_gb=0.8,
        disk_gb=0.5,
        description="The low-RAM chat model (the minimal installer profile).",
    ),
    ModelSpec(
        id="reranker",
        kind="reranker",
        provider="ollama",
        target="qwen3-reranker:4b",
        native_dims=None,
        ram_gb=3.5,
        disk_gb=2.5,
        pullable=False,  # placeholder: the Ollama registry has no such tag yet
        description=(
            "The rerank model (placeholder). The qwen3-reranker tag is not"
            " on the Ollama registry today, so the pull fails: serve the"
            " GGUF with llama-server and point reranking.base_url at it."
        ),
    ),
    ModelSpec(
        id="gliner",
        kind="extraction",
        provider="hf",
        target="fastino/gliner2-large-v1",
        native_dims=None,
        ram_gb=2.0,
        disk_gb=2.0,
        description="GLiNER2 weights for the ml extraction backend.",
    ),
    ModelSpec(
        id="relex",
        kind="extraction",
        provider="hf",
        target="knowledgator/gliner-relex-large-v1.0",
        native_dims=None,
        ram_gb=2.0,
        disk_gb=2.0,
        description="GLiNER-Relex relation weights for the ml extraction backend.",
    ),
    ModelSpec(
        id="ml",
        kind="extra",
        provider="extra",
        target="ml",
        native_dims=None,
        ram_gb=2.5,
        disk_gb=2.5,
        description=(
            "The [ml] pip extra (gliner2, gliner, huggingface_hub): the"
            " packages the ml extraction backend imports. Pull the weights"
            " too: gliner, then relex when relations matter."
        ),
    ),
    ModelSpec(
        id="latechunk",
        kind="extra",
        provider="extra",
        target="latechunk",
        native_dims=None,
        ram_gb=16.5,
        disk_gb=10.0,
        description=(
            "The [latechunk] extra plus the configured embedding model's"
            " HuggingFace twin (the 4B shipped default: 4k-token windows,"
            " one 16.5 GB encoder instance resident, 10 GB disk)."
        ),
    ),
    ModelSpec(
        id="setfit",
        kind="model",
        provider="hf",
        target="BAAI/bge-small-en-v1.5",
        native_dims=None,
        ram_gb=0.5,
        disk_gb=0.15,
        description=(
            "The SetFit tier-B classifier weights (loaded at the first"
            " tier-B classification with [setfit])."
        ),
    ),
    ModelSpec(
        id="labse",
        kind="model",
        provider="hf",
        target="sentence-transformers/LaBSE",
        native_dims=None,
        ram_gb=2.0,
        disk_gb=1.9,
        description=(
            "The LaBSE translation-quality weights (loaded at the first"
            " quality scoring with [quality])."
        ),
    ),
)

_BY_ID: dict[str, ModelSpec] = {spec.id: spec for spec in REGISTRY}


def spec_for(target: str) -> ModelSpec | None:
    """The registry row for an id or a provider tag, or None."""
    spec = _BY_ID.get(target)
    if spec is not None:
        return spec
    for spec in REGISTRY:
        if spec.target == target:
            return spec
    return None


__all__ = ["REGISTRY", "ModelSpec", "spec_for"]
