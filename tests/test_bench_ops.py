"""bench-ops harness: probe shapes, gate math, and the report contract."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

SEVEN_KEYS = (
    "bench_ops_route_register_load_p50_ms",
    "bench_ops_duckdb_chunk_write_p50_ms",
    "bench_ops_duckdb_entrel_write_p50_ms",
    "bench_ops_graph_batch_p50_ms",
    "bench_ops_embed_cache_decode_p50_ms",
    "bench_ops_embed_cache_encode_p50_ms",
    "bench_ops_config_load_p50_ms",
)


def _load(name: str) -> Any:
    """Import one bench script by path (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench = _load("bench_ops")


async def _fake_measure(iterations: int) -> dict[str, Any]:
    """The async measure stand-in (main runs it through asyncio.run)."""
    return _fake_measured()


def _fake_measured() -> dict[str, Any]:
    measured: dict[str, Any] = dict.fromkeys(SEVEN_KEYS, 1.0)
    measured["bench_ops_graph_batch_pg_p50_ms"] = None
    measured["bench_ops_latechunk_pool_p50_ms"] = None
    measured["bench_ops_latechunk_pool_degraded_p50_ms"] = None
    measured["bench_ops_embedding_mode_observed"] = "pooled"
    measured["screen_stage_split_s"] = {"load_s": 1.0, "convert_s": 1.0, "solve_s": 1.0}
    return measured


# ---------------------------------------------------------------------------
# report contract + gate math


def test_main_write_prints_all_seven_keys(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(bench, "measure", _fake_measure)
    assert bench.main(["--write"]) == 0
    line = capsys.readouterr().out.strip().splitlines()[-1]
    parsed = json.loads(line)
    for key in SEVEN_KEYS:
        assert key in parsed


def test_main_does_not_leak_the_dead_ollama_host(monkeypatch: Any, capsys: Any) -> None:
    """The in-process main() must not mutate the process env permanently.

    bench-ops measures with a dead Ollama host when none is configured, but
    the probes must read that through the measured call only: a permanent
    ``CORPUS_KB_OLLAMA_HOST`` leak poisons the conftest requires_ollama
    probe for every LATER test in the session (the probe is cached once),
    silently skipping every live-model leg.
    """
    monkeypatch.setattr(bench, "measure", _fake_measure)
    monkeypatch.delenv("CORPUS_KB_OLLAMA_HOST", raising=False)
    assert bench.main(["--write"]) == 0
    assert "CORPUS_KB_OLLAMA_HOST" not in os.environ


def test_main_check_fails_over_ceiling_and_passes_at_it(
    tmp_path: Any, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setattr(bench, "measure", _fake_measure)
    # load_ceilings reads the baselines path from ITS OWN module globals;
    # patch there (bench_ops imported the function object).
    monkeypatch.setitem(
        bench.load_ceilings.__globals__, "BASELINES_PATH", tmp_path / "baselines.json"
    )
    ceilings = dict.fromkeys(SEVEN_KEYS, 1.0)
    over = dict(ceilings, **{SEVEN_KEYS[0]: 0.5})
    (tmp_path / "baselines.json").write_text(json.dumps(ceilings), encoding="utf-8")
    assert bench.main(["--check"]) == 0  # equality passes
    (tmp_path / "baselines.json").write_text(json.dumps(over), encoding="utf-8")
    assert bench.main(["--check"]) == 1  # over fails
    assert f"{SEVEN_KEYS[0]} measured" in capsys.readouterr().err


def test_main_check_missing_ceilings_fails_loudly(
    tmp_path: Any, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setattr(bench, "measure", _fake_measure)
    monkeypatch.setitem(
        bench.load_ceilings.__globals__, "BASELINES_PATH", tmp_path / "baselines.json"
    )
    (tmp_path / "baselines.json").write_text("{}", encoding="utf-8")
    assert bench.main(["--check"]) == 1
    assert "Missing bench ceilings" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# probe drivers


def test_route_register_probe_has_ten_positive_samples() -> None:
    probes = _load("_bench_ops_probes")
    samples = probes.route_register_samples()
    assert len(samples) == probes.LOAD_ITERATIONS
    assert all(sample > 0.0 for sample in samples)


def test_codec_probe_round_trips_exactly() -> None:
    probes = _load("_bench_ops_probes")
    decode, encode = probes.codec_samples()
    assert len(decode) == probes.CODEC_OPS and len(encode) == probes.CODEC_OPS
    assert all(sample > 0.0 for sample in decode + encode)


def test_config_load_probe_has_ten_positive_samples() -> None:
    probes = _load("_bench_ops_probes")
    samples = probes.config_load_samples()
    assert len(samples) == probes.LOAD_ITERATIONS
    assert all(sample > 0.0 for sample in samples)


def test_latechunk_probe_skips_without_the_extra(monkeypatch: Any, capsys: Any) -> None:
    probes = _load("_bench_ops_probes")
    from corpus_kb.rag.embedders import late_chunk

    monkeypatch.setattr(late_chunk, "is_latechunk_installed", lambda: False)
    assert probes.latechunk_pool_samples() is None
    assert "SKIP latechunk pool" in capsys.readouterr().err


def test_latechunk_probe_pin_degenerate_contract(monkeypatch: Any) -> None:
    probes = _load("_bench_ops_probes")
    from corpus_kb.rag.embedders import late_chunk

    monkeypatch.setattr(late_chunk, "is_latechunk_installed", lambda: True)
    import importlib.util

    if importlib.util.find_spec("torch") is None:
        pytest.skip("torch absent (extras-less CI): the patched gate cannot drive the torch arm")
    samples = probes.latechunk_pool_samples() or ([], [], [])
    normal, degraded, torch_normal = samples
    assert len(normal) == probes.POOL_ITERATIONS
    assert len(torch_normal) == probes.POOL_ITERATIONS
    assert degraded and all(sample >= 0.0 for sample in degraded)


# ---------------------------------------------------------------------------
# DuckDB write-path drivers


def test_chunk_write_probe_times_the_pair() -> None:
    duck = _load("_bench_ops_duckdb")
    samples = asyncio.run(duck.chunk_write_samples(1))
    assert len(samples) == 1 and samples[0] > 0.0


def test_entrel_write_probe_times_the_pair() -> None:
    duck = _load("_bench_ops_duckdb")
    samples = asyncio.run(duck.entrel_write_samples(1))
    assert len(samples) == 1 and samples[0] > 0.0


def test_graph_batch_probe_times_the_pair() -> None:
    duck = _load("_bench_ops_duckdb")
    samples = asyncio.run(duck.graph_batch_samples(1))
    assert len(samples) == 1 and samples[0] > 0.0


# ---------------------------------------------------------------------------
# report-only extras


def test_screen_stage_split_records_all_stages(monkeypatch: Any) -> None:
    """A small matrix still walks every stage (dims stay at the schema width)."""
    monkeypatch.setattr(bench, "MATRIX_DOCS", 300)
    stages = asyncio.run(bench.screen_stage_split())
    assert {"load_s", "convert_s", "solve_s", "wall_s"} <= set(stages)
    assert stages["wall_s"] >= sum(stages[name] for name in ("load_s", "convert_s", "solve_s"))


def test_embedding_mode_observed_is_honest(monkeypatch: Any) -> None:
    """Ollama down must not fake the mode: late chunking runs without it.

    With the latechunk extra installed the degraded ingest records
    "late-chunking" (the HF stack is local — the W2-c activation); the
    extras-less CI env records the honest pooled fallback.
    """
    monkeypatch.setenv("CORPUS_KB_OLLAMA_HOST", "http://127.0.0.1:9")
    mode = asyncio.run(bench.embedding_mode_observed())
    from corpus_kb.rag.embedders import is_latechunk_installed

    assert mode == ("late-chunking" if is_latechunk_installed() else "pooled")


def test_skip_duckdb_mode_nulls_the_store_probes(monkeypatch: Any, capsys: Any) -> None:
    """The windows-CI leg skips the DuckDB probes honestly (runner FS pathology).

    The in-process probes still run; every store-backed key goes null with a
    typed SKIP line, and no store driver is invoked.
    """
    duck = _load("_bench_ops_duckdb")

    def _refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no store driver may run in skip-duckdb mode")

    monkeypatch.setenv("CORPUS_KB_BENCH_OPS_SKIP_DUCKDB", "1")
    monkeypatch.setattr(duck, "chunk_write_samples", _refuse)
    monkeypatch.setattr(duck, "entrel_write_samples", _refuse)
    monkeypatch.setattr(duck, "graph_batch_samples", _refuse)
    measured = asyncio.run(bench.measure(1))
    for key in (
        "bench_ops_duckdb_chunk_write_p50_ms",
        "bench_ops_duckdb_entrel_write_p50_ms",
        "bench_ops_graph_batch_p50_ms",
        "bench_ops_graph_batch_pg_p50_ms",
        "bench_ops_embedding_mode_observed",
    ):
        assert measured[key] is None
    err = capsys.readouterr().err
    assert "SKIP duckdb probes" in err
    assert measured["bench_ops_route_register_load_p50_ms"] > 0.0
    assert measured["bench_ops_embed_cache_decode_p50_ms"] > 0.0
    assert measured["bench_ops_config_load_p50_ms"] > 0.0
    assert measured["screen_stage_split_s"] is None
