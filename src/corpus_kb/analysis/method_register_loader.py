"""Loader for the analysis method register.

Reads the register YAML (repo path first, packaged mirror next), validates
it against the models, enforces the repo id ledger 01-33, and merges the
entry-point plugin rows (``method_register_plugins``). The schema models
and the ``EXPECTED_IDS`` ledger live in ``method_register``; the routing
checks live in ``method_register_routing``. One loader, many callers.

Process-lifetime caching (perf-program W2-a): validated registers and their
precomputed :class:`PhraseIndex` are cached per
``(resolved source path, st_mtime_ns, st_size, plugin rows)``. Returned
:class:`MethodRegister` objects are frozen and shared across callers; do not
mutate returned instances or their nested lists.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import yaml

from corpus_kb.analysis.method_register import MethodRecord, MethodRegister
from corpus_kb.analysis.method_register_ids import EXPECTED_IDS, is_plugin_id
from corpus_kb.analysis.method_register_plugins import load_plugin_records
from corpus_kb.analysis.question_router_centroids import PhraseIndex, build_phrase_index
from corpus_kb.analysis.settings import load_analysis_settings
from corpus_kb.errors import ValidationError


@dataclass(frozen=True)
class _RegisterCacheEntry:
    """One fully validated register paired with its precomputed phrase index."""

    register: MethodRegister
    phrase_index: PhraseIndex


_CACHE_LOCK = threading.Lock()
_REGISTER_CACHE: dict[str, tuple[tuple[int, int], tuple[str, ...], _RegisterCacheEntry]] = {}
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


def _check_repo_ledger(register: MethodRegister, source: str) -> None:
    """Repo rows must cover 01-33 exactly once, with no other ids."""
    ids = [record.id for record in register.methods]
    missing = sorted(EXPECTED_IDS - set(ids))
    duplicated = sorted({one for one in ids if ids.count(one) > 1})
    extra = sorted(set(ids) - EXPECTED_IDS)
    if missing or duplicated or extra:
        raise ValidationError(
            f"Analysis method register {source}: expected ids "
            f"{min(EXPECTED_IDS)} to {max(EXPECTED_IDS)} exactly once. "
            f"missing: {missing or 'none'}. duplicated: {duplicated or 'none'}. "
            f"non-repo: {extra or 'none'}."
        )


def _check_plugin_ids(plugin_records: tuple[MethodRecord, ...], source: str) -> None:
    """Plugin rows must use namespaced ids, unique and outside the repo ledger."""
    seen: set[str] = set()
    for record in plugin_records:
        if record.id in EXPECTED_IDS:
            raise ValidationError(
                f"Analysis method register {source}: plugin id {record.id!r} is reserved "
                f"for repo rows {min(EXPECTED_IDS)} to {max(EXPECTED_IDS)}."
            )
        if not is_plugin_id(record.id):
            raise ValidationError(
                f"Analysis method register {source}: plugin id {record.id!r} must be "
                "namespaced with a zero-padded ordinal like 'acme:01'."
            )
        if record.id in seen:
            raise ValidationError(
                f"Analysis method register {source}: duplicate plugin id {record.id!r}."
            )
        seen.add(record.id)


def _parse_and_validate(
    resolved: Path, source: str, plugin_records: tuple[MethodRecord, ...]
) -> _RegisterCacheEntry:
    """Parse YAML, validate repo + plugin rows, and build the phrase index."""
    text = resolved.read_text(encoding="utf-8")
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise ValidationError(f"Analysis method register must be a YAML mapping: {source}")
    try:
        repo_register = MethodRegister.model_validate(raw)
    except Exception as exc:
        raise ValidationError(f"Malformed analysis method register {source}: {exc}") from exc
    _check_repo_ledger(repo_register, source)
    _check_plugin_ids(plugin_records, source)
    if not plugin_records:
        return _RegisterCacheEntry(
            register=repo_register, phrase_index=build_phrase_index(repo_register)
        )
    merged_raw = {
        **raw,
        "methods": [
            *raw["methods"],
            *(record.model_dump(mode="json") for record in plugin_records),
        ],
    }
    try:
        register = MethodRegister.model_validate(merged_raw)
    except Exception as exc:
        raise ValidationError(f"Malformed merged analysis method register {source}: {exc}") from exc
    return _RegisterCacheEntry(register=register, phrase_index=build_phrase_index(register))


def load_method_register(config: dict[str, object] | None = None) -> MethodRegister:
    """Load and validate the register. Repo path first, packaged mirror next.

    Process-lifetime cache keyed by ``(resolved path, st_mtime_ns, st_size,
    plugin rows)``. Hit returns the cached immutable :class:`MethodRegister`
    without re-parsing; miss parses, validates, enforces the id ledger,
    merges plugin rows, and precomputes the phrase index once. Callers MUST
    NOT mutate the returned object or nested lists.
    """
    source, resolved = _resolve_source(config)
    resolved_key = str(resolved)
    plugin_records = load_plugin_records()
    plugin_key = tuple(record.model_dump_json() for record in plugin_records)

    with _CACHE_LOCK:
        stat = resolved.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _REGISTER_CACHE.get(resolved_key)
        if cached is not None and cached[0] == stamp and cached[1] == plugin_key:
            return cached[2].register
        entry = _parse_and_validate(resolved, source, plugin_records)
        if cached is not None:
            _INDEX_BY_REG_ID.pop(id(cached[2].register), None)
        _REGISTER_CACHE[resolved_key] = (stamp, plugin_key, entry)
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
