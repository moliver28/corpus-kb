"""Loader for the analysis method register.

Reads the register YAML (repo path first, packaged mirror next), validates
it against the models, and enforces the complete id ledger. The schema
models and the ``EXPECTED_IDS`` ledger live in ``method_register``; the
routing checks live in ``method_register_routing``. One loader, many callers.

Process-lifetime caching (perf-program W2-a): validated registers and their
precomputed :class:`PhraseIndex` are cached per
``(resolved source path, st_mtime_ns, st_size)``. Returned
:class:`MethodRegister` objects are frozen and shared across callers; do not
mutate returned instances or their nested lists.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import yaml

from corpus_kb.analysis.method_register import MethodRegister
from corpus_kb.analysis.method_register_ids import EXPECTED_IDS
from corpus_kb.analysis.question_router_centroids import PhraseIndex, build_phrase_index
from corpus_kb.analysis.settings import load_analysis_settings
from corpus_kb.errors import ValidationError


@dataclass(frozen=True)
class _RegisterCacheEntry:
    """One fully validated register paired with its precomputed phrase index."""

    register: MethodRegister
    phrase_index: PhraseIndex


_CACHE_LOCK = threading.Lock()
_REGISTER_CACHE: dict[str, tuple[tuple[int, int], _RegisterCacheEntry]] = {}
_INDEX_BY_REG_ID: dict[int, tuple[MethodRegister, PhraseIndex]] = {}


def _packaged_register_path(file_name: str) -> Path | None:
    """The packaged mirror inside the installed ``corpus_kb`` package."""
    ref = resources.files("corpus_kb") / "config" / file_name
    if not ref.is_file():
        return None
    with resources.as_file(ref) as path:
        return path


def _resolve_source(config: dict[str, object] | None) -> tuple[str, Path]:
    """Resolve the register file path: repo path first, packaged mirror next."""
    settings = load_analysis_settings(config if config is not None else {})
    relative = Path(settings.method_register_path)
    repo_path = relative if relative.is_absolute() else Path.cwd() / relative
    if repo_path.exists():
        return str(repo_path), repo_path.resolve()
    packaged = _packaged_register_path(relative.name)
    if packaged is None:
        raise ValueError(
            f"Analysis method register not found: {settings.method_register_path}. "
            "Set analysis.method_register_path or restore the packaged mirror."
        )
    return str(packaged), packaged.resolve()


def _parse_and_validate(resolved: Path, source: str) -> _RegisterCacheEntry:
    """Parse YAML, validate the register schema + id ledger, and build the phrase index."""
    text = resolved.read_text(encoding="utf-8")
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise ValidationError(f"Analysis method register must be a YAML mapping: {source}")
    try:
        register = MethodRegister.model_validate(raw)
    except Exception as exc:
        raise ValidationError(f"Malformed analysis method register {source}: {exc}") from exc
    ids = [record.id for record in register.methods]
    missing = sorted(EXPECTED_IDS - set(ids))
    duplicated = sorted({one for one in ids if ids.count(one) > 1})
    if missing or duplicated:
        raise ValidationError(
            f"Analysis method register {source}: expected ids "
            f"{min(EXPECTED_IDS)} to {max(EXPECTED_IDS)} exactly once. "
            f"missing: {missing or 'none'}. duplicated: {duplicated or 'none'}."
        )
    return _RegisterCacheEntry(register=register, phrase_index=build_phrase_index(register))


def load_method_register(config: dict[str, object] | None = None) -> MethodRegister:
    """Load and validate the register. Repo path first, packaged mirror next.

    Process-lifetime cache keyed by ``(resolved path, st_mtime_ns, st_size)``.
    Hit returns the cached immutable :class:`MethodRegister` without re-parsing;
    miss parses, validates, enforces the id ledger, and precomputes the phrase
    index once. Callers MUST NOT mutate the returned object or nested lists.
    """
    source, resolved = _resolve_source(config)
    resolved_key = str(resolved)

    with _CACHE_LOCK:
        stat = resolved.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _REGISTER_CACHE.get(resolved_key)
        if cached is not None and cached[0] == stamp:
            return cached[1].register
        entry = _parse_and_validate(resolved, source)
        if cached is not None:
            _INDEX_BY_REG_ID.pop(id(cached[1].register), None)
        _REGISTER_CACHE[resolved_key] = (stamp, entry)
        _INDEX_BY_REG_ID[id(entry.register)] = (entry.register, entry.phrase_index)
        return entry.register


def phrase_index_for(register: MethodRegister) -> PhraseIndex:
    """Return the precomputed phrase index for ``register`` (cached when loaded via this module).

    Falls back to computing the index on demand for registers constructed
    outside :func:`load_method_register` (such as unit-test fixtures).
    """
    with _CACHE_LOCK:
        hit = _INDEX_BY_REG_ID.get(id(register))
        if hit is not None and hit[0] is register:
            return hit[1]
    return build_phrase_index(register)
