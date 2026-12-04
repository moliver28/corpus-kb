"""Per-model late-chunking facts (perf program W2-c).

ONE table pairing every token-level-capable ``embedding.model`` tag with
the HuggingFace twin the latechunk stack loads, its native output width,
and the sliding-window plan its size can afford. The late-chunk model IS
``embedding.model`` — no separate config key; the HF repo id and the
window plan are DERIVED facts, not settings.

Window economics: a 16k-token window needs an activation footprint only
the 0.6B model fits in on an 8-16GB machine. The 4B (the shipped default)
and 8B models take 4k/2k windows with stride proportional (window / 8,
the same ratio the 0.6B plan ships). ``ram_gb`` is the steady-state
resident estimate for the ingest path (ONE encoder instance since the
pooled arm loads lazily); ``disk_gb`` counts the HF cache entry.

An unknown model raises :class:`~corpus_kb.errors.ConfigError`: callers
treat that as "late chunking cannot resolve this model" and fall back to
pooled with the reason in the note.
"""

from __future__ import annotations

from dataclasses import dataclass

from corpus_kb.errors import ConfigError


@dataclass(frozen=True)
class LateChunkModelProfile:
    """The late-chunking facts for one ``embedding.model`` value."""

    embedding_model: str
    hf_repo: str
    dimensions: int
    window_tokens: int
    stride_tokens: int
    ram_gb: float
    disk_gb: float


LATE_CHUNK_MODEL_PROFILES: tuple[LateChunkModelProfile, ...] = (
    LateChunkModelProfile(
        embedding_model="qwen3-embedding:0.6b",
        hf_repo="Qwen/Qwen3-Embedding-0.6B",
        dimensions=1024,
        window_tokens=16_384,
        stride_tokens=2_048,
        ram_gb=2.5,
        disk_gb=2.5,
    ),
    LateChunkModelProfile(
        embedding_model="qwen3-embedding:4b",
        hf_repo="Qwen/Qwen3-Embedding-4B",
        dimensions=2560,
        window_tokens=4_096,
        stride_tokens=512,
        ram_gb=16.5,
        disk_gb=10.0,
    ),
    LateChunkModelProfile(
        embedding_model="qwen3-embedding:8b-q8_0",
        hf_repo="Qwen/Qwen3-Embedding-8B",
        dimensions=4096,
        window_tokens=2_048,
        stride_tokens=256,
        ram_gb=33.0,
        disk_gb=17.0,
    ),
)


def resolve_late_chunk_profile(model: str) -> LateChunkModelProfile:
    """The profile for an ``embedding.model`` tag or an HF repo id.

    Both forms resolve so the ingest selection can pass the configured tag
    while the G1 benchmark keeps passing the HF id it pins.
    """
    for profile in LATE_CHUNK_MODEL_PROFILES:
        if model in (profile.embedding_model, profile.hf_repo):
            return profile
    known = ", ".join(p.embedding_model for p in LATE_CHUNK_MODEL_PROFILES)
    raise ConfigError(f"no late-chunking model profile for {model!r}; known models: {known}")


def late_chunk_dimensions(model: str) -> int | None:
    """The model's native late-chunking width, or None when unknown.

    ``None`` means "cannot predict before the load": the caller falls back
    to the construct-then-check path instead of refusing early.
    """
    try:
        return resolve_late_chunk_profile(model).dimensions
    except ConfigError:
        return None


__all__ = [
    "LATE_CHUNK_MODEL_PROFILES",
    "LateChunkModelProfile",
    "late_chunk_dimensions",
    "resolve_late_chunk_profile",
]
