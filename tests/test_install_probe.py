"""Install probe: determinism, schema, idempotent re-run, honest skips.

The full-probe tests run the probe twice. ``machine.json`` holds machine
facts only, so two runs agree byte for byte. ``machine_timings.json``
holds the timing trials; it is schema-checked, never byte-compared. A
CI red on byte equality now means the machine facts moved — a real
fault, not a timing flake.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import pytest

from corpus_kb._setup.probe import bindings, bootrows, hardware
from corpus_kb._setup.probe import gpu as gpu_probe
from corpus_kb._setup.probe.collect import ProbeResult, run_probe
from corpus_kb._setup.probe.writers import (
    BINDINGS_FILE,
    BOOT_MS_EDGES,
    IDLE_CPU_PCT_EDGES,
    IDLE_RSS_MB_EDGES,
    MACHINE_FILE,
    MS_BAND_EDGES,
    TIMINGS_FILE,
    quantize_band,
    skip,
    stable_band,
)

#: Full key paths the machine.json (facts) schema test requires. Skip
#: records count as present — the schema must hold when a sensor is absent.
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
    "schema_version",
    "fingerprint.id",
    "blas.provider",
    "blas.accelerate",
    "hardware.gpu.vram_bytes",
    "pages.large_pages.state",
    "model_runtime.verdict",
)

#: Full key paths the machine_timings.json schema test requires. The
#: same skip-stands-in rule applies.
TIMING_KEYS: tuple[str, ...] = (
    "trials.dram_bandwidth",
    "trials.dram_bandwidth.gbps_band",
    "trials.blas_thread_sweep",
    "trials.blas_thread_sweep.threads",
    "trials.query_bind",
    "trials.query_bind.per_value_ms_band",
    "trials.query_bind.list_2560_ms_band",
    "trials.query_bind.text_vector_2560_ms_band",
    "trials.vector_scan",
    "trials.vector_scan.scale",
    "trials.vector_scan.numba_int8",
    "trials.vector_scan.vram_int8_fused",
    "trials.model_runtime",
    "loopback_refusals.refusal_ipv4_ms_band",
    "loopback_refusals.refusal_ipv6_ms_band",
    "degraded.embed_refusal",
    "degraded.embed_refusal.ipv4_band",
    "degraded.embed_refusal.ipv6_band",
    "degraded.search_lexical_rrf",
    "degraded.search_lexical_rrf.results",
    "degraded.search_lexical_rrf.top_k",
    "degraded.search_lexical_rrf.warm_ms_band",
    "degraded.ingest_write_only",
    "degraded.ingest_write_only.chunks_per_doc",
    "degraded.ingest_write_only.statements_per_doc",
    "degraded.ingest_write_only.per_doc_ms_band",
    "degraded.ingest_write_only.per_statement_ms_band",
    "degraded.boot_to_first_use.degraded_boot_to_first_use_ms_band",
    "degraded.boot_to_first_use.runs",
    "degraded.boot_to_first_use.poll",
    "degraded.idle_engine.idle_cpu_pct_band",
    "degraded.idle_engine.idle_rss_mb_band",
    "degraded.idle_engine.window_s",
)

#: A band value is a band name like ``b0_50`` or ``b8500_inf``: the low
#: edge, then an underscore and the high edge (a number) or ``inf``
#: for the open-ended top band of the ladder.
BAND_NAME = re.compile(r"^b[\d.]+_(inf|[\d.]+)$")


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
    run_a = run_probe(dir_a, with_trials=True, with_fixture_rows=True, trial_scale="smoke")
    machine_a = (dir_a / MACHINE_FILE).read_bytes()
    (dir_b / MACHINE_FILE).write_bytes(machine_a)
    (dir_b / TIMINGS_FILE).write_bytes(b"{}\n")
    (dir_b / BINDINGS_FILE).write_bytes((dir_a / BINDINGS_FILE).read_bytes())
    run_b = run_probe(dir_b, with_trials=True, with_fixture_rows=True, trial_scale="smoke")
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
    """Every machine-facts row key exists in machine.json."""
    payload = probe_runs["a"].machine
    for dotted in REQUIRED_KEYS:
        try:
            _resolve(dotted, payload)
        except KeyError:
            pytest.fail(f"missing key: {dotted}")


def test_timings_schema_rows_present(probe_runs: dict[str, ProbeResult]) -> None:
    """Every timing row key exists; each band value is a band or a skip."""
    timings = probe_runs["a"].timings
    for dotted in TIMING_KEYS:
        try:
            _resolve(dotted, timings)
        except KeyError:
            pytest.fail(f"missing key: {dotted}")
    for path, value in _band_leaves(timings):
        assert _is_band_or_skip(value), f"illegal band value at: {path}"


def test_idempotent_rerun_overwrites_timings(probe_runs: dict[str, Any]) -> None:
    """A re-run over a stale timings file rewrites the full payload."""
    import json

    raw = (probe_runs["dir_b"] / TIMINGS_FILE).read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    assert payload["schema_version"] == 1
    assert "loopback_refusals" in payload
    assert "trials" in payload
    assert "degraded" in payload
    # The Wave 0c boot sections rewrite too: the stale junk in the file
    # is gone and the not-run skip records stand.
    assert payload["degraded"]["boot_to_first_use"]["status"] == "skipped"
    assert payload["degraded"]["idle_engine"]["status"] == "skipped"


def _band_leaves(node: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Leaf values under keys that name a band, with their dotted paths."""
    found: list[tuple[str, Any]] = []
    if not isinstance(node, dict):
        return found
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if key.endswith("_band"):
            found.append((path, value))
        else:
            found.extend(_band_leaves(value, path))
    return found


def _is_band_or_skip(value: Any) -> bool:
    """A band key holds a band name or an honest skip record."""
    if isinstance(value, dict):
        return value.get("status") == "skipped" and isinstance(value.get("reason"), str)
    return isinstance(value, str) and BAND_NAME.match(value) is not None


def test_honest_skip_when_sensors_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent sensors produce skip records, never failures."""
    import json
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setitem(sys.modules, "duckdb", None)
    result = run_probe(tmp_path, with_trials=True, with_fixture_rows=True, trial_scale="smoke")
    skip_names = set(result.skip_names)
    assert "hardware.gpu" in skip_names
    assert "trials.query_bind" in skip_names
    assert "degraded.search_lexical_rrf" in skip_names
    assert "degraded.ingest_write_only" in skip_names
    # The boot rows default to not-run; the schema still holds.
    assert "degraded.boot_to_first_use" in skip_names
    assert "degraded.idle_engine" in skip_names
    machine = json.loads((tmp_path / MACHINE_FILE).read_text(encoding="utf-8"))
    assert machine["hardware"]["gpu"]["status"] == "skipped"
    timings = json.loads((tmp_path / TIMINGS_FILE).read_text(encoding="utf-8"))
    assert timings["trials"]["query_bind"]["status"] == "skipped"
    assert timings["degraded"]["search_lexical_rrf"]["status"] == "skipped"
    assert timings["degraded"]["ingest_write_only"]["status"] == "skipped"
    assert timings["degraded"]["boot_to_first_use"]["status"] == "skipped"
    assert timings["degraded"]["idle_engine"]["status"] == "skipped"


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
    first = bindings.resolve_bindings(measured)
    second = bindings.resolve_bindings(dict(measured))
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
        bindings.resolve_bindings(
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


def test_boot_band_edges_hold_the_wave_0c_gate() -> None:
    """The BOOT_MS_EDGES ladder carries the 1 s gate edge (Wave 0c).

    A boot at or under 1000 ms bands at ``b650_1000``; one over it falls
    into the next band, so the gate edge is exact, not fuzzy.
    """
    assert quantize_band(999.9, BOOT_MS_EDGES) == "b650_1000"
    assert quantize_band(1000.1, BOOT_MS_EDGES) == "b1000_1600"
    assert quantize_band(2500.0, BOOT_MS_EDGES) == "b1600_2600"
    assert quantize_band(5000.0, BOOT_MS_EDGES) == "b4200_inf"


def test_idle_ladders_bound_the_new_rows() -> None:
    """The idle CPU and RSS ladders band their medians at the edges."""
    assert quantize_band(0.4, IDLE_CPU_PCT_EDGES) == "b0_0.5"
    assert quantize_band(1.5, IDLE_CPU_PCT_EDGES) == "b1_2"
    assert quantize_band(60.0, IDLE_CPU_PCT_EDGES) == "b50_inf"
    assert quantize_band(100.0, IDLE_RSS_MB_EDGES) == "b64_128"
    assert quantize_band(2000.0, IDLE_RSS_MB_EDGES) == "b1024_inf"


class _FakeProc:
    """Just enough process shape for the faked boot flow."""

    def __init__(self) -> None:
        self.pid = 424242


def test_boot_rows_band_the_fabricated_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tight fabricated boot samples band; the row shapes hold.

    The spawn helpers are faked, so the test pays no real boots and no
    idle window; it pins the row assembly (schema keys, band names).
    """
    import types

    monkeypatch.setitem(sys.modules, "duckdb", types.ModuleType("duckdb"))
    monkeypatch.setattr(bootrows, "console_script", lambda: "corpus-kb")
    monkeypatch.setattr("corpus_kb._setup.setup_duckdb.preinstall_extensions", lambda: 0)
    monkeypatch.setattr(bootrows, "one_boot", lambda exe, tmp, port: (830.0, _FakeProc()))
    monkeypatch.setattr(bootrows, "terminate_tree", lambda proc: None)
    monkeypatch.setattr(
        bootrows,
        "_idle_watch",
        lambda proc: {
            "idle_cpu_pct_band": "b0_0.5",
            "idle_rss_mb_band": "b128_256",
            "window_s": 60.0,
            "samples": 6,
            "source": "psutil-idle-window",
        },
    )
    rows = bootrows.boot_rows()
    boot = rows["boot_to_first_use"]
    assert boot["degraded_boot_to_first_use_ms_band"] == "b650_1000"
    assert boot["runs"] == 3
    assert boot["poll"] == "GET /api/ingest/status"
    idle = rows["idle_engine"]
    assert idle["idle_cpu_pct_band"] == "b0_0.5"
    assert idle["idle_rss_mb_band"] == "b128_256"


def test_boot_rows_skip_honestly_when_a_boot_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A boot that never serves skips both rows with the reason set."""
    import types

    monkeypatch.setitem(sys.modules, "duckdb", types.ModuleType("duckdb"))
    monkeypatch.setattr(bootrows, "console_script", lambda: "corpus-kb")
    monkeypatch.setattr("corpus_kb._setup.setup_duckdb.preinstall_extensions", lambda: 0)
    monkeypatch.setattr(bootrows, "one_boot", lambda exe, tmp, port: (None, _FakeProc()))
    monkeypatch.setattr(bootrows, "terminate_tree", lambda proc: None)
    rows = bootrows.boot_rows()
    for section in ("boot_to_first_use", "idle_engine"):
        row = rows[section]
        assert row["status"] == "skipped"
        assert "did not serve" in row["reason"]


def test_boot_rows_skip_without_the_console_script(monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine without the corpus-kb script records skips, no boots."""
    import types

    monkeypatch.setitem(sys.modules, "duckdb", types.ModuleType("duckdb"))
    monkeypatch.setattr(bootrows, "console_script", lambda: None)
    rows = bootrows.boot_rows()
    assert rows["boot_to_first_use"]["status"] == "skipped"
    assert rows["idle_engine"]["status"] == "skipped"


# ---------------------------------------------------------------------------
# Model runtime verdict (issue #787): presence-based, fixed order
# ---------------------------------------------------------------------------


def test_model_runtime_metal_on_darwin_arm64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    row = gpu_probe.model_runtime_row({"models": []})
    assert row["verdict"] == "metal"
    assert row["reason"] == "darwin arm64"


def test_model_runtime_cuda_when_gpu_row_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The fixed order answers metal first on darwin; pin a non-darwin
    # platform so the patched GPU row drives the verdict on any OS.
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "win32")
    gpu = {"models": ["NVIDIA GeForce RTX 3080"], "vram_bytes": 1}
    row = gpu_probe.model_runtime_row(gpu)
    assert row["verdict"] == "cuda"
    assert "RTX 3080" in row["reason"]


def test_model_runtime_vulkan_needs_vulkaninfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "win32")
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: "vulkaninfo")
    monkeypatch.setattr(
        "corpus_kb._setup.probe.gpu._run",
        lambda command, timeout=30.0: "GPU0 : discrete",
    )
    row = gpu_probe.model_runtime_row({"models": []})
    assert row["verdict"] == "vulkan"


def test_model_runtime_cpu_is_the_last_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "win32")
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: None)
    row = gpu_probe.model_runtime_row({"models": []})
    assert row["verdict"] == "cpu"
    assert row["reason"] == "no accelerated backend present"


def test_machine_json_carries_the_model_runtime_row(
    probe_runs: dict[str, ProbeResult],
) -> None:
    row = probe_runs["a"].machine["model_runtime"]
    assert row["verdict"] in {"metal", "cuda", "vulkan", "cpu"}
    assert row["reason"]
    assert row["source"]


def test_gpu_row_parses_nvidia_smi_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: "nvidia-smi")
    monkeypatch.setattr(
        "corpus_kb._setup.probe.gpu._run",
        lambda command, timeout=30.0: "NVIDIA GeForce RTX 3080, 12288\n",
    )
    row = gpu_probe.gpu_row()
    assert row["models"] == ["NVIDIA GeForce RTX 3080"]
    assert row["vram_bytes"] == 12288 * 1024 * 1024
    assert row["memory_model"] == "discrete"


def test_gpu_row_skips_when_smi_has_no_usable_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: "nvidia-smi")
    monkeypatch.setattr("corpus_kb._setup.probe.gpu._run", lambda command, timeout=30.0: "n/a")
    row = gpu_probe.gpu_row()
    assert row["status"] == "skipped"


def test_gpu_row_skips_when_smi_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: "nvidia-smi")
    monkeypatch.setattr("corpus_kb._setup.probe.gpu._run", lambda command, timeout=30.0: None)
    row = gpu_probe.gpu_row()
    assert row["status"] == "skipped"


def test_gpu_row_skips_when_smi_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.shutil.which", lambda name: None)
    row = gpu_probe.gpu_row()
    assert row["status"] == "skipped"


def test_memory_model_unified_on_darwin_arm64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert gpu_probe.memory_model_row({"models": ["Apple M2"]}) == "unified"


def test_memory_model_none_when_gpu_row_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The darwin gate answers unified first; pin a non-darwin platform so
    # the patched GPU row drives the verdict on any OS.
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "win32")
    assert gpu_probe.memory_model_row({"status": "skipped"}) is None


def test_memory_model_discrete_on_nvidia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same darwin-first gate as the skipped-row test above: pin win32.
    monkeypatch.setattr("corpus_kb._setup.probe.gpu.sys.platform", "win32")
    gpu = {"models": ["NVIDIA GeForce RTX 3080"], "memory_model": "discrete"}
    assert gpu_probe.memory_model_row(gpu) == "discrete"
