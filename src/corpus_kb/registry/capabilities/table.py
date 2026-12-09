"""The one capability table: registry model rows + the F1 rows (design F1).

The table is ONE surface. Model-family rows wrap the W1-d ``ModelSpec``
registry (extend, never fork: the same ids, targets, and providers
``models pull | list | use`` serve); the section-5 kinds join them
here. ``probe_all`` computes every answer once per process (computes-
once, section F1) and classifies rows into the doctor's three lists:
reused, lazy (will download on first use), and missing (blocks a
feature). The exit code never reads this table.
"""

from __future__ import annotations

from dataclasses import dataclass

from corpus_kb.models.registry import REGISTRY, ModelSpec
from corpus_kb.registry.capabilities.base import (
    KIND_MODEL,
    KIND_PYTHON_EXTRA,
    MISSING,
    PRESENT,
    ProbeContext,
    ProbeFn,
    ProvisionFn,
    ProvisionResult,
    Row,
)
from corpus_kb.registry.capabilities.rows import capability_rows

#: The W1-d model-family kinds and their section-5 kind.
_SECTION5_KIND: dict[str, str] = {
    "embedding": KIND_MODEL,
    "llm": KIND_MODEL,
    "reranker": KIND_MODEL,
    "extraction": KIND_MODEL,
    "extra": KIND_PYTHON_EXTRA,
}

#: The registry extra ids and their find_spec markers (the W1-d probes).
_REGISTRY_EXTRA_MARKERS: dict[str, str] = {"latechunk": "transformers", "ml": "gliner2"}

#: Registry rows whose absence blocks a configured default feature.
_REGISTRY_REQUIRED: frozenset[str] = frozenset({"embedding", "llm"})

#: The reuse line per provider kind.
_REUSE_BY_PROVIDER: dict[str, str] = {
    "ollama": "the shared Ollama client embeds and generates with it",
    "hf": "loaded at first use through the hub cache",
    "extra": "imported when the feature runs",
}

#: The W4 Ollama class per model-family kind (degraded program). A kind
#: outside the map binds no class; the class rows are the table's
#: machine-readable answer for "which class does this model serve".
_CLASS_BY_MODEL_KIND: dict[str, str | None] = {
    "embedding": "embed",
    "llm": "generate",
    "reranker": "rerank",
}


def _model_probe(spec: ModelSpec) -> ProbeFn:
    """The probe for one registry row, per provider (call-time imports)."""
    from corpus_kb.registry.capabilities import probes

    async def _probe(ctx: ProbeContext) -> str:
        if spec.provider == "ollama":
            return await probes.probe_ollama_model(ctx, spec.target)
        if spec.provider == "hf":
            return await probes.probe_hf_weights(ctx, spec.target)
        marker = _REGISTRY_EXTRA_MARKERS.get(spec.id, spec.target)
        return await probes.probe_extra(ctx, marker)

    return _probe


def _model_provision(spec: ModelSpec) -> ProvisionFn:
    """The provision for one registry row: the W1-d pull (Law 3 inside)."""
    from corpus_kb.models.ops import pull_model

    async def _provision(_ctx: ProbeContext) -> ProvisionResult:
        status, _provider, note = await pull_model(spec.id)
        return ProvisionResult(ok=status == "success", note=note)

    return _provision


def _model_rows() -> tuple[Row, ...]:
    """Wrap every registry row (extend, never fork)."""
    rows: list[Row] = []
    for spec in REGISTRY:
        rows.append(
            Row(
                id=spec.id,
                kind=_SECTION5_KIND.get(spec.kind, spec.kind),
                probe=_model_probe(spec),  # type check: closure matches ProbeFn
                provision=_model_provision(spec),
                reuse=_REUSE_BY_PROVIDER.get(spec.provider, "used when configured"),
                trigger="explicit" if spec.provider == "extra" else "first-use:models.pull",
                owner="W1-d",
                required=spec.id in _REGISTRY_REQUIRED,
                hint=f"run: corpus-kb models pull {spec.id}",
                ollama_class=_CLASS_BY_MODEL_KIND.get(spec.kind),
                needs_vectors=None,
            )
        )
    return tuple(rows)


@dataclass
class CapabilityLists:
    """The doctor's three lists, in stable row order."""

    reused: tuple[Row, ...]
    lazy: tuple[Row, ...]
    missing: tuple[Row, ...]


_table_cache: tuple[Row, ...] | None = None
_probe_cache: dict[str, str] = {}


def reset_table_cache() -> None:
    """Test seam: drop the table and every probe answer."""
    global _table_cache
    _table_cache = None
    _probe_cache.clear()


def reset_probe_answers() -> None:
    """Test seam: drop the per-process probe answers only."""
    _probe_cache.clear()


def all_rows() -> tuple[Row, ...]:
    """The full table: model rows first (W1-d order), then the F1 rows."""
    global _table_cache
    if _table_cache is None:
        _table_cache = (*_model_rows(), *capability_rows())
    return _table_cache


async def probe_all(ctx: ProbeContext) -> dict[str, str]:
    """Every applying row's probe answer, computed once per process.

    Rows whose ``applies`` rejects this config are absent from the
    answer map. A probe that raises answers ``missing`` — the table is
    read-only and never lets one bad probe break the doctor.
    """
    answers: dict[str, str] = {}
    for row in all_rows():
        if row.applies is not None and not row.applies(ctx.config):
            continue
        if row.id in _probe_cache:
            answers[row.id] = _probe_cache[row.id]
            continue
        try:
            answer = await row.probe(ctx)
        except Exception:
            answer = MISSING
        _probe_cache[row.id] = answer
        answers[row.id] = answer
    return answers


async def classify(ctx: ProbeContext) -> CapabilityLists:
    """The doctor's three lists: reused, lazy, missing (stable order)."""
    answers = await probe_all(ctx)
    reused: list[Row] = []
    lazy: list[Row] = []
    missing: list[Row] = []
    for row in all_rows():
        if row.applies is not None and not row.applies(ctx.config):
            continue
        answer = answers.get(row.id, MISSING)
        if answer == PRESENT:
            reused.append(row)
        elif row.required:
            missing.append(row)
        else:
            lazy.append(row)
    return CapabilityLists(reused=tuple(reused), lazy=tuple(lazy), missing=tuple(missing))


async def provision_if_missing(row: Row, ctx: ProbeContext) -> ProvisionResult:
    """The row contract engine (Law 1): probe, then provision at most once.

    A row whose probe says present never reaches its provision — the
    Law 1 test walks every row with a fake-present environment and a
    spy that must record zero calls. The answer carries the row id so
    a caller's note names the artifact.
    """
    status = await row.probe(ctx)
    if status == PRESENT:
        note = f"{row.id} is already present; nothing was provisioned."
        return ProvisionResult(ok=True, note=note)
    result = await row.provision(ctx)
    return result


__all__ = [
    "CapabilityLists",
    "all_rows",
    "classify",
    "probe_all",
    "provision_if_missing",
    "reset_probe_answers",
    "reset_table_cache",
]
