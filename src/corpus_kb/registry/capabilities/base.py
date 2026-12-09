"""The capability table contract (moving-parts design F1, section 5).

One row per machine capability. Each row names what it is (``kind``),
how the runtime checks it (``probe``), how it arrives when missing
(``provision``), how a present one is bound (``reuse``), what wakes the
first download (``trigger``), and which wave owns it (``owner``). The
probe only reads, with a bounded wait. The provision runs only after
the probe says missing (Law 1), adds only the named part (L3), and
returns a note instead of acting when the row's own dependency is
absent (Law 3).

Model rows carry ``revision`` and ``digest``; the probe checks the
pinned revision and a download verifies the digest.

The kinds are the section-5 set: ``service``, ``model``, ``python-extra``,
``native-lib``, ``extension``, ``image``, ``file``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

#: Probe answers (section 5).
PRESENT = "present"
MISSING = "missing"
INCOMPATIBLE = "incompatible"

#: The section-5 kind set.
KIND_SERVICE = "service"
KIND_MODEL = "model"
KIND_PYTHON_EXTRA = "python-extra"
KIND_NATIVE_LIB = "native-lib"
KIND_EXTENSION = "extension"
KIND_IMAGE = "image"
KIND_FILE = "file"

#: Section-5 kinds, in the order the design names them.
SECTION5_KINDS = (
    KIND_SERVICE,
    KIND_MODEL,
    KIND_PYTHON_EXTRA,
    KIND_NATIVE_LIB,
    KIND_EXTENSION,
    KIND_IMAGE,
    KIND_FILE,
)

#: The Ollama capability classes (degraded program W4). A row's
#: ``ollama_class`` names the one class its feature depends on;
#: ``None`` says the row binds no class. ``needs_vectors`` says the
#: feature reads stored vectors; ``None`` says not known.
OLLAMA_CLASSES: tuple[str, ...] = ("embed", "generate", "rerank")


@dataclass
class ProbeContext:
    """The facts probes read. Probes never mutate and never raise.

    ``ollama_ok`` carries the caller's own Ollama answer (the doctor
    already probes it); ``None`` means "not known, probe it yourself".
    """

    config: dict[str, object]
    conn_str: str = ""
    ollama_ok: bool | None = None


@dataclass(frozen=True)
class ProvisionResult:
    """One honest provision answer: did it land, and what happened."""

    ok: bool
    note: str


#: The row callable contracts (section 5).
ProbeFn = Callable[[ProbeContext], Awaitable[str]]
ProvisionFn = Callable[[ProbeContext], Awaitable[ProvisionResult]]
AppliesFn = Callable[[dict[str, object]], bool]


@dataclass(frozen=True)
class Row:
    """One capability row (section 5 field set)."""

    id: str
    kind: str
    probe: ProbeFn
    provision: ProvisionFn
    reuse: str
    trigger: str
    owner: str
    required: bool = False
    revision: str | None = None
    digest: str | None = None
    hint: str = ""
    applies: AppliesFn | None = None
    #: Degraded program W4: the row's Ollama class and vector need.
    #: Optional keys with ``None`` defaults, so absent rows stay valid.
    ollama_class: str | None = None
    needs_vectors: bool | None = None


def backend_is(config: dict[str, object], backend: str) -> bool:
    """True when the resolved backend names ``backend`` (the row applies).

    Delegates to the ONE backend resolver (``_setup.doctor_engine``), so
    the env override and the shipped DuckDB default read the same way
    the doctor reads them.
    """
    from corpus_kb._setup.doctor_engine import resolved_backend

    return resolved_backend(cast("dict[str, Any]", config)) == backend


def to_thread_provision(fn: Callable[[], ProvisionResult]) -> ProvisionFn:
    """Wrap one no-argument sync provision so rows stay awaitable."""

    async def _run(_ctx: ProbeContext) -> ProvisionResult:
        import asyncio

        return await asyncio.to_thread(fn)

    return _run


def note_provision(line: str) -> ProvisionFn:
    """A Law-3 note provision: the row reports; nothing is provisioned."""

    async def _run(_ctx: ProbeContext) -> ProvisionResult:
        return note_result(line)

    return _run


def on_backend(backend: str) -> AppliesFn:
    """An ``applies`` predicate pinned to one storage backend."""

    def _run(config: dict[str, object]) -> bool:
        return backend_is(config, backend)

    return _run


def note_result(note: str) -> ProvisionResult:
    """The Law-3 note answer: nothing was provisioned, one honest line."""
    return ProvisionResult(ok=False, note=note)


__all__ = [
    "INCOMPATIBLE",
    "KIND_EXTENSION",
    "KIND_FILE",
    "KIND_IMAGE",
    "KIND_MODEL",
    "KIND_NATIVE_LIB",
    "KIND_PYTHON_EXTRA",
    "KIND_SERVICE",
    "MISSING",
    "OLLAMA_CLASSES",
    "PRESENT",
    "SECTION5_KINDS",
    "AppliesFn",
    "ProbeContext",
    "ProbeFn",
    "ProvisionFn",
    "ProvisionResult",
    "Row",
    "backend_is",
    "note_provision",
    "note_result",
    "on_backend",
    "to_thread_provision",
]
