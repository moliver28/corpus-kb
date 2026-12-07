"""W3-d mtime-cache behavior for the config and ontology loaders.

The caches are keyed on every input the loaders read (file mtimes, the
known env-var tuple, the working directory), so a warm cache can never
serve a stale tree: any input change produces a new key. The invalidation
seams cover the write paths whose mtime bump a fast writer could collide
with. Loads inside per-query and per-document chains now parse once.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from corpus_kb._setup.config_writeback import write_model_key
from corpus_kb.config import invalidate_config_cache, load_config
from corpus_kb.ontology import invalidate_ontology_cache, load_ontology

_MIN_ONTOLOGY_V1 = "entity_types:\n  - Person\nrelation_types:\n  - WROTE\n"
# Same byte length as V1: the size term in the cache key must not break the
# mtime-collision simulation in the seam test.
_MIN_ONTOLOGY_V2 = "entity_types:\n  - Organi\nrelation_types:\n  - WROTE\n"


@pytest.fixture(autouse=True)
def _isolated_loader_state(tmp_path, monkeypatch):
    """One clean loader state per test: empty caches, no config env, own cwd."""
    invalidate_config_cache()
    invalidate_ontology_cache()
    monkeypatch.delenv("CORPUS_KB_CONFIG", raising=False)
    monkeypatch.delenv("CORPUS_KB_CONFIG_OVERLAY", raising=False)
    monkeypatch.chdir(tmp_path)
    yield
    invalidate_config_cache()
    invalidate_ontology_cache()


def _mtime_ns(path: Path) -> int:
    return path.stat().st_mtime_ns


def _rewrite_with_mtime(path: Path, text: str, mtime_ns: int) -> None:
    """Rewrite the file, then pin its mtime (simulates a fast-write collision)."""
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _config_with_model(path: Path, model: str) -> Path:
    path.write_text(f"embedding:\n  model: {model}\n", encoding="utf-8")
    return path


def test_warm_load_matches_cold_and_is_isolated(tmp_path):
    """A warm load equals the cold load; mutating one result poisons nothing."""
    config_file = _config_with_model(tmp_path / "config.yaml", "model-a")

    cold = load_config()
    warm = load_config()
    assert warm == cold
    assert warm["embedding"]["model"] == "model-a"

    warm["embedding"]["model"] = "mutated"
    assert load_config()["embedding"]["model"] == "model-a"
    assert config_file.read_text(encoding="utf-8").startswith("embedding:")


def test_env_change_invalidates(tmp_path, monkeypatch):
    """Env vars sit in the cache key, so env priority survives a warm cache."""
    _config_with_model(tmp_path / "config.yaml", "model-a")

    monkeypatch.setenv("CORPUS_KB_EMBEDDING_MODEL", "from-env")
    assert load_config()["embedding"]["model"] == "from-env"

    monkeypatch.delenv("CORPUS_KB_EMBEDDING_MODEL")
    assert load_config()["embedding"]["model"] == "model-a"

    monkeypatch.setenv("CORPUS_KB_EMBEDDING_MODEL", "from-env-2")
    assert load_config()["embedding"]["model"] == "from-env-2"


def test_file_edit_invalidates(tmp_path):
    """An mtime bump (os.utime) is enough: the new file is loaded fresh."""
    config_file = _config_with_model(tmp_path / "config.yaml", "model-a")
    assert load_config()["embedding"]["model"] == "model-a"

    bumped = _mtime_ns(config_file) + 1_000_000
    _rewrite_with_mtime(config_file, "embedding:\n  model: model-b\n", bumped)
    assert load_config()["embedding"]["model"] == "model-b"


def test_seam_resets_after_mtime_collision(tmp_path):
    """The seam clears a warm entry even when the key would collide."""
    config_file = _config_with_model(tmp_path / "config.yaml", "model-a")
    assert load_config()["embedding"]["model"] == "model-a"
    pinned = _mtime_ns(config_file)

    _rewrite_with_mtime(config_file, "embedding:\n  model: model-b\n", pinned)
    assert load_config()["embedding"]["model"] == "model-a"  # warm cache, same key

    invalidate_config_cache()
    assert load_config()["embedding"]["model"] == "model-b"


def test_cwd_change_invalidates(tmp_path, monkeypatch):
    """./config.yaml discovery is cwd-relative, so cwd sits in the key."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _config_with_model(first / "config.yaml", "model-1")
    _config_with_model(second / "config.yaml", "model-2")

    monkeypatch.chdir(first)
    assert load_config()["embedding"]["model"] == "model-1"
    monkeypatch.chdir(second)
    assert load_config()["embedding"]["model"] == "model-2"


def test_writeback_calls_the_seam(tmp_path, monkeypatch):
    """The config writer clears the cache after every successful write."""
    import corpus_kb._setup.config_writeback as writeback

    calls: list[str] = []
    real_invalidate = writeback.invalidate_config_cache

    def spy() -> None:
        calls.append("called")
        real_invalidate()

    monkeypatch.setattr(writeback, "invalidate_config_cache", spy)
    target = tmp_path / "config.yaml"
    _config_with_model(target, "model-a")
    assert load_config()["embedding"]["model"] == "model-a"

    write_model_key(target, "embedding", "model", "model-z")
    assert calls, "write_model_key must call invalidate_config_cache()"
    assert load_config()["embedding"]["model"] == "model-z"


def test_write_atomic_calls_the_seam(tmp_path, monkeypatch):
    """The calibrate writer clears the cache after every successful write."""
    import corpus_kb.tools.config_edit as config_edit

    calls: list[str] = []
    real_invalidate = config_edit.invalidate_config_cache

    def spy() -> None:
        calls.append("called")
        real_invalidate()

    monkeypatch.setattr(config_edit, "invalidate_config_cache", spy)
    config_file = _config_with_model(tmp_path / "config.yaml", "model-a")
    assert load_config()["embedding"]["model"] == "model-a"
    pinned = _mtime_ns(config_file)

    config_edit.write_atomic(config_file, "embedding:\n  model: model-z\n")
    os.utime(config_file, ns=(pinned, pinned))  # simulate a fast-write collision
    assert calls, "write_atomic must call invalidate_config_cache()"
    assert load_config()["embedding"]["model"] == "model-z"


def test_setup_user_config_writer_calls_the_seam(tmp_path, monkeypatch):
    """The setup config writer clears the cache after every write (F2d)."""
    import corpus_kb._setup.config_writeback as config_writeback
    import corpus_kb._setup.setup_steps as setup_steps

    calls: list[str] = []
    real_invalidate = config_writeback.invalidate_config_cache

    def spy() -> None:
        calls.append("called")
        real_invalidate()

    monkeypatch.setattr(config_writeback, "invalidate_config_cache", spy)
    monkeypatch.setattr(setup_steps, "DEFAULT_CONFIG_PATH", tmp_path / "absent-home.yaml")
    target = tmp_path / "config.yaml"
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(target))

    dsn = "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"
    config = {"embedding": {"model": "model-a"}}
    assert setup_steps.setup_update_config(config, "cpu", apply=True, dsn=dsn) == 0
    assert calls, "setup_update_config must call invalidate_config_cache()"
    assert target.exists()


def test_ontology_warm_load_returns_a_detached_copy(tmp_path):
    """One parse per file state; every caller gets its own validated copy."""
    ontology_file = tmp_path / "ontology.yaml"
    ontology_file.write_text(_MIN_ONTOLOGY_V1, encoding="utf-8")

    first = load_ontology(ontology_file)
    second = load_ontology(ontology_file)
    assert first == second
    assert first is not second
    assert first.entity_types == ["Person"]


def test_ontology_caller_mutation_cannot_poison_the_cache(tmp_path):
    """Mutating a loaded ontology touches only that copy; the cache stays clean."""
    ontology_file = tmp_path / "ontology.yaml"
    ontology_file.write_text(_MIN_ONTOLOGY_V1, encoding="utf-8")

    first = load_ontology(ontology_file)
    first.entity_types.append("HACK")
    first.version = "poison"

    second = load_ontology(ontology_file)
    assert second.entity_types == ["Person"]
    assert second.version is None


def test_ontology_edit_invalidates(tmp_path):
    """A rewritten ontology file (later mtime) loads its new vocabulary."""
    ontology_file = tmp_path / "ontology.yaml"
    ontology_file.write_text(_MIN_ONTOLOGY_V1, encoding="utf-8")
    assert load_ontology(ontology_file).entity_types == ["Person"]

    bumped = _mtime_ns(ontology_file) + 1_000_000
    _rewrite_with_mtime(ontology_file, _MIN_ONTOLOGY_V2, bumped)
    assert load_ontology(ontology_file).entity_types == ["Organi"]


def test_ontology_seam_resets_after_mtime_collision(tmp_path):
    """The ontology seam clears a warm entry even when the key would collide."""
    ontology_file = tmp_path / "ontology.yaml"
    ontology_file.write_text(_MIN_ONTOLOGY_V1, encoding="utf-8")
    assert load_ontology(ontology_file).entity_types == ["Person"]
    pinned = _mtime_ns(ontology_file)

    _rewrite_with_mtime(ontology_file, _MIN_ONTOLOGY_V2, pinned)
    assert load_ontology(ontology_file).entity_types == ["Person"]  # warm, same key

    invalidate_ontology_cache()
    assert load_ontology(ontology_file).entity_types == ["Organi"]


def test_ontology_missing_file_still_raises(tmp_path):
    """A missing file raises; a later load of a now-present file works."""
    missing = tmp_path / "absent.yaml"
    with pytest.raises(ValueError, match="not found"):
        load_ontology(missing)
    missing.write_text(_MIN_ONTOLOGY_V1, encoding="utf-8")
    assert load_ontology(missing).entity_types == ["Person"]
