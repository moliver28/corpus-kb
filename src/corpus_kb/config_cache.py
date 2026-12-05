"""The mtime-keyed cache behind ``load_config`` (perf program W3-d).

``load_config`` re-parses the defaults tree, the operator YAML (plus
overlays) and the env layer on EVERY call — today inside per-query and
per-document chains. This module holds the last parse keyed on every
input the load reads, so an unchanged environment returns a detached
copy of one parse instead of re-reading the world:

- the explicit ``path`` argument and the working directory (discovery),
- the resolved main file's ``mtime_ns`` (a rewritten file gets a new key),
- the packaged ``config.yaml`` ``mtime_ns`` (an upgraded install gets a new key),
- every overlay path + ``mtime_ns`` (a new study overlay gets a new key),
- the full tuple of ``KNOWN_CORPUS_KB_ENV_VARS`` values (env priority holds).

Callers still own their tree: both hit and miss return a detached copy,
so mutating one loaded config can never poison the cache (the contract
``get_default_config`` already gives its callers). ``invalidate_config_cache``
is the write-path seam — ``config_writeback`` calls it after every
successful write. The discovery scan here mirrors ``load_config``'s
documented order (explicit path, ``CORPUS_KB_CONFIG``, ``./config.yaml``,
packaged default); it performs existence checks and ``stat`` calls only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

_CONFIG_CACHE: dict[tuple[object, ...], dict[str, Any]] = {}


def invalidate_config_cache() -> None:
    """Drop every cached ``load_config`` result (the config-writer seam)."""
    _CONFIG_CACHE.clear()


def config_cache_get(path: str | None) -> dict[str, Any] | None:
    """The detached cached config for this exact input set, or None."""
    cached = _CONFIG_CACHE.get(_cache_key(path))
    return _detach_tree(cached) if cached is not None else None


def config_cache_put(path: str | None, config: dict[str, Any]) -> dict[str, Any]:
    """Store one parse under this input set; return a detached copy."""
    _CONFIG_CACHE[_cache_key(path)] = _detach_tree(config)
    return _detach_tree(config)


def _cache_key(path: str | None) -> tuple[object, ...]:
    """Every input ``load_config`` reads, with mtimes; same key = same result."""
    from corpus_kb.config import KNOWN_CORPUS_KB_ENV_VARS, config_overlay_paths

    # Discovery mirrors load_config's documented order: the explicit path
    # (or CORPUS_KB_CONFIG), then ./config.yaml; the packaged default is
    # the last resort. Keep the two scans in lockstep.
    first_choice: Path | None = None
    if path:
        first_choice = Path(path)
    elif env_path := os.environ.get("CORPUS_KB_CONFIG"):
        first_choice = Path(env_path)
    main: Path | None = None
    for candidate in (p for p in (first_choice, Path.cwd() / "config.yaml") if p is not None):
        if candidate.exists():
            main = candidate
            break
    return (
        path,
        str(Path.cwd()),
        _file_state(main),
        _file_state(_packaged_config_path()),
        tuple((str(overlay), _mtime_ns(overlay)) for overlay in config_overlay_paths()),
        tuple(sorted((name, os.environ.get(name)) for name in KNOWN_CORPUS_KB_ENV_VARS)),
    )


def _file_state(path: Path | None) -> tuple[str, int | None]:
    """(resolved path, mtime_ns) for one file, or a stable missing marker."""
    if path is None:
        return ("", None)
    try:
        return (str(path.resolve()), path.stat().st_mtime_ns)
    except OSError:
        return (str(path), None)


def _mtime_ns(path: Path) -> int | None:
    """The file's mtime_ns, or None when it does not exist yet."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _packaged_config_path() -> Path | None:
    """The packaged config.yaml as a real file, or None (zip installs)."""
    import importlib.resources as resources

    ref = resources.files("corpus_kb") / "config.yaml"
    try:
        candidate = Path(str(ref))
    except (TypeError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def _detach_tree(value: Any) -> Any:
    """Copy plain config trees deeply enough that no nested dict or list is
    shared. Config values are YAML scalars, dicts and lists only — the
    schemaless case config.py documents — so Any is the honest leaf type."""
    if isinstance(value, dict):
        return {key: _detach_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_detach_tree(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_detach_tree(item) for item in value)
    return value
