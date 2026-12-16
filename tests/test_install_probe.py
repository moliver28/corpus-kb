"""Install probe: determinism, schema, idempotent re-run, honest skips.

The full-probe tests run the probe twice; two runs agree byte for byte
because raw timings never enter the canonical files (bands only, ladders
whose edges sit far from the measured physics). A CI red on byte
equality means a band straddled an edge on that machine — diagnosable
from the diff of the two payloads.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from corpus_kb._setup.probe import hardware
from corpus_kb._setup.probe.collect import ProbeResult, run_probe
from corpus_kb._setup.probe.writers import (
    BINDINGS_FILE,
    MACHINE_FILE,
    MS_BAND_EDGES,
    resolve_bindings,
    skip,
    stable_band,
)

#: Full key paths the schema test requires. Skip records count as
#: present — the schema must hold even when a sensor is absent.
REQUIRED_KEYS: tuple[str, ...] = (
    "hardware.isa.arch",
    "hardware.isa.avx2",
    "hardware.isa.avx512_f",
    "hardware.isa.f16c",
    "hardware.isa.fma3",
    "hardware.isa.avx512_vnni",
    "hardware.isa.neon",
    "hardware.isa.os_feature_api",
    "hardware.cores",
    "hardware.cache",
    "hardware.memory_topology",
    "hardware.ram_bytes",
    "hardware.gpu",
    "hardware.memory_model",
    "os.system",
    "os.page_size_bytes",
    "pages.large_pages",
    "pages.huge_pages",
    "loopback.first_family",
    "loopback.refusal_ipv4_ms_band",
    "schema_version",
    "fingerprint.id",
    "blas.provider",
    "blas.accelerate",
    "trials.dram_bandwidth",
    "trials.blas_thread_sweep",
    "trials.query_bind",
    "degraded.embed_refusal",
    "degraded.search_lexical_rrf",
    "degraded.search_lexical_rrf.results",
    "degraded.search_lexical_rrf.top_k",
    "degraded.ingest_write_only",
    "degraded.ingest_write_only.chunks_per_doc",
    "degraded.ingest_write_only.per_doc_ms_band",
    "degraded.ingest_write_only.statements_per_doc",
    "trials.dram_bandwidth.gbps_band",
    "trials.blas_thread_sweep.threads",
    "trials.query_bind.per_value_ms_band",
    "trials.query_bind.list_2560_ms_band",
    "trials.query_bind.text_vector_2560_ms_band",
    "loopback.refusal_ipv6_ms_band",
    "hardware.gpu.vram_bytes",
    "pages.large_pages.state",
)


def _resolve(dotted: str, payload: dict[str, Any]) -> Any:
    """Walk a dotted path; a skip record stands in for its whole subtree."""
    node: Any = payload
    for part in dotted.split("."):
        if isinstance(node, dict) and node.get("status") == "skipped":
            return node
        node = node[part]
    return node


@pytest.fixture(scope="module")
def probe_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ProbeResult]:
    """Two full probe runs: one fresh, one idempotent re-run over a copy."""
    dir_a = tmp_path_factory.mktemp("probe_a")
    dir_b = tmp_path_factory.mktemp("probe_b")
    run_a = run_probe(dir_a, with_trials=True, with_fixture_rows=True)
    machine_a = (dir_a / MACHINE_FILE).read_bytes()
    (dir_b / MACHINE_FILE).write_bytes(machine_a)
    (dir_b / BINDINGS_FILE).write_bytes((dir_a / BINDINGS_FILE).read_bytes())
    run_b = run_probe(dir_b, with_trials=True, with_fixture_rows=True)
    return {"a": run_a, "b": run_b, "dir_a": dir_a, "dir_b": dir_b}


def test_two_runs_byte_identical(probe_runs: dict[str, ProbeResult]) -> None:
    """Two runs agree byte for byte (D8); raw timings stay out of the file."""
    machine_a = (probe_runs["dir_a"] / MACHINE_FILE).read_bytes()
    machine_b = (probe_runs["dir_b"] / MACHINE_FILE).read_bytes()
    assert machine_a == machine_b


def test_idempotent_rerun_overwrites_identically(probe_runs: dict[str, Any]) -> None:
    """A re-run over existing files rewrites the same bytes (D9)."""
    machine_a = (probe_runs["dir_a"] / MACHINE_FILE).read_bytes()
    machine_b = (probe_runs["dir_b"] / MACHINE_FILE).read_bytes()
    assert machine_a == machine_b


def test_schema_rows_present(probe_runs: dict[str, ProbeResult]) -> None:
    """Every §4 + §14 + degraded row key exists in the payload."""
    payload = probe_runs["a"].machine
    for dotted in REQUIRED_KEYS:
        try:
            _resolve(dotted, payload)
        except KeyError:
            pytest.fail(f"missing key: {dotted}")


def test_honest_skip_when_sensors_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent sensors produce skip records, never failures."""
    import json
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setitem(sys.modules, "duckdb", None)
    result = run_probe(tmp_path, with_trials=True, with_fixture_rows=True)
    skip_names = set(result.skip_names)
    assert "hardware.gpu" in skip_names
    assert "trials.query_bind" in skip_names
    assert "degraded.search_lexical_rrf" in skip_names
    assert "degraded.ingest_write_only" in skip_names
    machine = json.loads((tmp_path / MACHINE_FILE).read_text(encoding="utf-8"))
    assert machine["hardware"]["gpu"]["status"] == "skipped"
    assert machine["trials"]["query_bind"]["status"] == "skipped"
    assert machine["degraded"]["search_lexical_rrf"]["status"] == "skipped"


def test_linux_cache_sizes_parse_unit_suffixes(monkeypatch: pytest.MonkeyPatch) -> None:
    """sysfs cache sizes like '32K' parse into bytes, not crashes."""
    sysfs = {
        "/sys/devices/system/cpu/cpu0/cache/index0/level": "1\n",
        "/sys/devices/system/cpu/cpu0/cache/index0/size": "32K\n",
        "/sys/devices/system/cpu/cpu0/cache/index1/level": "1\n",
        "/sys/devices/system/cpu/cpu0/cache/index1/size": "32k\n",
        "/sys/devices/system/cpu/cpu0/cache/index2/level": "2\n",
        "/sys/devices/system/cpu/cpu0/cache/index2/size": "1024K\n",
        "/sys/devices/system/cpu/cpu0/cache/index3/level": "3\n",
        "/sys/devices/system/cpu/cpu0/cache/index3/size": "16384K\n",
    }
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_read_text", lambda path: sysfs.get(path))
    row = hardware.cache_row(cim=None)
    assert row["l1_bytes"] == 64 * 1024
    assert row["l2_bytes"] == 1024 * 1024
    assert row["l3_bytes"] == 16384 * 1024
    assert row["source"] == "sysfs-cache"


def test_linux_cache_sizes_skip_when_unparseable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unparseable sysfs cache sizes give an honest skip, never a crash."""
    sysfs = {
        "/sys/devices/system/cpu/cpu0/cache/index0/level": "1\n",
        "/sys/devices/system/cpu/cpu0/cache/index0/size": "not-a-size\n",
    }
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_read_text", lambda path: sysfs.get(path))
    assert hardware.cache_row(cim=None)["status"] == "skipped"


def test_replay_resolver_is_pure_and_deterministic() -> None:
    """D6 replay: bindings resolve from a fixture table, no hardware."""
    measured = {
        "trials": {
            "query_bind": {
                "list_2560_ms_band": "b500_900",
                "text_vector_2560_ms_band": "b0_20",
            },
            "blas_thread_sweep": {"winner_threads": 4},
        },
        "hardware": {
            "cores": {"physical": 10},
            "ram_bytes": {"bytes": 34359738368},
        },
    }
    first = resolve_bindings(measured)
    second = resolve_bindings(dict(measured))
    assert first == second
    assert first["vector_write_route"]["chosen"] == "text_literal"
    assert first["blas_threads"]["decided_by"] == "deferred"
    assert first["storage_engine"]["chosen"] == {"threads": 10, "memory_limit_gb": 20}
    for family in (
        "vector_scan",
        "arena_derivation",
        "solve",
        "approximate_index",
        "model_runtime",
    ):
        assert first[family]["decided_by"] == "default"


def test_skip_helper_shape() -> None:
    """The skip record shape is stable for consumers."""
    row = skip("A reason.")
    assert row == {"status": "skipped", "reason": "A reason."}
    assert (
        resolve_bindings(
            {
                "trials": {"query_bind": skip("x"), "blas_thread_sweep": skip("x")},
                "hardware": {"cores": skip("x"), "ram_bytes": skip("x")},
            }
        )["vector_write_route"]["decided_by"]
        == "default"
    )


def test_stable_band_tight_samples_record_band() -> None:
    """Tight samples band their median; the p75/p25 spread stays under 1.5."""
    tight = [10.0, 10.4, 10.1, 10.3, 10.2]
    assert stable_band(tight, MS_BAND_EDGES) == "b0_50"


def test_stable_band_noisy_samples_record_skip() -> None:
    """Noisy samples (p75/p25 about 2x) record a skip, never a band."""
    noisy = [41.0, 88.0, 42.0, 95.0, 40.0]
    row = stable_band(noisy, MS_BAND_EDGES)
    assert isinstance(row, dict)
    assert row["status"] == "skipped"
    assert "too noisy" in row["reason"]


def test_stable_band_boundary_ratio_records_band() -> None:
    """A p75/p25 ratio of exactly 1.5 records the band, not a skip.

    The gate compares with "more than", so the boundary side is chosen
    toward recording: p25 = 40.0 and p75 = 60.0 give 60/40 = 1.5.
    """
    edge = [40.0, 40.0, 52.0, 60.0, 60.0]
    assert stable_band(edge, MS_BAND_EDGES) == "b50_150"
