"""Tests for the process-lifetime analysis method register cache (perf-program W2-a).

Covers: cached object identity on hit, ``os.utime`` mtime invalidation,
file-size invalidation at identical mtime, id-ledger enforcement on first
load (no error caching), model immutability, precomputed phrase index
reuse + determinism parity, and thread-safe concurrent cold loads.

Kept as a sibling module to ``tests/test_method_register.py`` (pinned at its
1132-line ``max_file_lines`` ceiling, same split pattern as
``test_method_register_dataflow.py`` and ``test_method_register_difficulty.py``).
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

import pydantic
import pytest
import yaml

from corpus_kb.analysis.method_register import MethodRegister
from corpus_kb.analysis.method_register_loader import load_method_register, phrase_index_for
from corpus_kb.analysis.question_router import route_question
from corpus_kb.analysis.question_router_centroids import idf_weights
from corpus_kb.errors import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
ROOT_YAML = REPO_ROOT / "config" / "analysis_methods.yaml"


def _copy_register(tmp_path: Path, name: str = "register.yaml") -> tuple[Path, dict[str, object]]:
    """Copy the real register into ``tmp_path`` so each test owns a fresh path."""
    target = tmp_path / name
    shutil.copyfile(ROOT_YAML, target)
    return target, {"analysis": {"method_register_path": str(target)}}


def _spy_safe_load(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count real ``yaml.safe_load`` invocations without changing behavior."""
    calls: list[int] = []
    real_safe_load = yaml.safe_load

    def counting_safe_load(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real_safe_load(*args, **kwargs)

    monkeypatch.setattr(yaml, "safe_load", counting_safe_load)
    return calls


def test_cache_hit_returns_same_object_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two loads of an unchanged file parse once and return the exact same object."""
    _, config = _copy_register(tmp_path)
    calls = _spy_safe_load(monkeypatch)

    first = load_method_register(config)
    second = load_method_register(config)

    assert first is second
    assert len(calls) == 1


def test_mtime_bump_via_os_utime_re_parses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An ``os.utime`` mtime bump invalidates the cache on the very next call."""
    target, config = _copy_register(tmp_path)
    calls = _spy_safe_load(monkeypatch)

    first = load_method_register(config)
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))

    second = load_method_register(config)
    third = load_method_register(config)

    assert second is not first
    assert third is second
    assert len(calls) == 2


def test_size_change_at_same_mtime_re_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A size change invalidates the cache even if mtime is restored."""
    target, config = _copy_register(tmp_path)
    calls = _spy_safe_load(monkeypatch)

    first = load_method_register(config)
    stat = target.stat()
    target.write_text(target.read_text(encoding="utf-8") + "\n# size bump\n", encoding="utf-8")
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    second = load_method_register(config)

    assert second is not first
    assert len(calls) == 2


def test_ledger_error_raised_on_first_load_and_never_cached(tmp_path: Path) -> None:
    """A register missing an id raises on first load and is not cached."""
    raw = yaml.safe_load(ROOT_YAML.read_text(encoding="utf-8"))
    raw["methods"] = [row for row in raw["methods"] if row["id"] != "15"]
    for row in raw["methods"]:
        if row.get("after"):
            row["after"] = [mid for mid in row["after"] if mid != "15"]
    target = tmp_path / "missing_id.yaml"
    target.write_text(yaml.safe_dump(raw), encoding="utf-8")
    config: dict[str, object] = {"analysis": {"method_register_path": str(target)}}

    with pytest.raises(ValidationError, match="01 to 33"):
        load_method_register(config)
    with pytest.raises(ValidationError, match="01 to 33"):
        load_method_register(config)

    # Restoring the valid register at the same path loads cleanly.
    shutil.copyfile(ROOT_YAML, target)
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    recovered = load_method_register(config)
    assert len(recovered.methods) == 33


def test_cached_register_is_immutable(tmp_path: Path) -> None:
    """Cached ``MethodRegister`` and nested ``MethodRecord`` block attribute mutation."""
    _, config = _copy_register(tmp_path)
    register = load_method_register(config)

    for target_obj, field_name, value in (
        (register, "register_version", "9.9.9"),
        (register.methods[0], "name", "mutated"),
    ):
        with pytest.raises(pydantic.ValidationError):
            setattr(target_obj, field_name, value)


def test_precomputed_phrase_index_reused_and_matches_direct_route(tmp_path: Path) -> None:
    """The phrase index is built once per version and reproduces uncached routing."""
    target, config = _copy_register(tmp_path)
    first = load_method_register(config)
    index_a = phrase_index_for(first)
    index_b = phrase_index_for(first)

    assert index_a is index_b
    assert dict(index_a.idf_weights) == idf_weights(first)

    # Determinism check: cached route == uncached fresh-model route.
    uncached = MethodRegister.model_validate(first.model_dump())
    question = "What words come up most often in these documents?"
    cached_route = route_question(question, first, None, None)
    direct_route = route_question(question, uncached, None, None)
    assert cached_route.status == direct_route.status
    assert cached_route.intent == direct_route.intent
    assert cached_route.trace == direct_route.trace
    assert [r.id for r in cached_route.ranked] == [r.id for r in direct_route.ranked]

    # Bumping mtime rebuilds the phrase index alongside the new register.
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    second = load_method_register(config)
    assert phrase_index_for(second) is not index_a


def test_concurrent_callers_safe_and_observe_no_partial_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent cold callers parse once and all receive the complete cached pair."""
    _, config = _copy_register(tmp_path)
    calls = _spy_safe_load(monkeypatch)
    workers = 8
    barrier = threading.Barrier(workers)
    registers: list[MethodRegister] = []
    indices: list[object] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait()
            reg = load_method_register(config)
            idx = phrase_index_for(reg)
            route = route_question("which theme grew over time", reg, None, None)
            assert len(reg.methods) == 33
            assert len(idx.entries) == 33
            assert route.status in {"resolved", "ambiguous"}
            with guard:
                registers.append(reg)
                indices.append(idx)
        except BaseException as exc:  # pragma: no cover - assertion target
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(registers) == workers
    assert len({id(reg) for reg in registers}) == 1
    assert len({id(idx) for idx in indices}) == 1
    assert len(calls) == 1


def test_distinct_paths_do_not_collide_in_cache(tmp_path: Path) -> None:
    """Two distinct register files keep independent cache entries."""
    _, config_a = _copy_register(tmp_path, "a.yaml")
    _, config_b = _copy_register(tmp_path, "b.yaml")

    reg_a1 = load_method_register(config_a)
    reg_b1 = load_method_register(config_b)
    reg_a2 = load_method_register(config_a)

    assert reg_a1 is not reg_b1
    assert reg_a2 is reg_a1
