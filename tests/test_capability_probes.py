"""The capability probe body tests (moving-parts F1).

The pin tests seed probe answers; these tests run the probe BODIES
against fakes and real local state, so every read path is covered:
module probes, hub-cache globs, the tags memo, the DuckDB file and
extension queries, the executable probes, the live-server probe, and
the note provisions.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from corpus_kb.registry.capabilities import probes, probes_system
from corpus_kb.registry.capabilities.base import MISSING, PRESENT, ProbeContext
from corpus_kb.registry.capabilities.probes import (
    POSTGRES_IMAGE,
    _ollama_tags,
    hub_weights_present,
    module_present,
)
from corpus_kb.registry.capabilities.probes_system import probe_duckdb_file

_DUCKDB: dict[str, object] = {"database": {"backend": "duckdb", "connection_string": ""}}


def _ctx(config: dict[str, object] | None = None, conn_str: str = "") -> ProbeContext:
    return ProbeContext(config=dict(config) if config else dict(_DUCKDB), conn_str=conn_str)


def _run(coro: Any) -> Any:
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def _fresh_tags() -> Any:
    probes._tags_cache = None
    probes._tags_answered = False
    yield
    probes._tags_cache = None
    probes._tags_answered = False


def test_module_present_answers_for_a_real_module() -> None:
    assert module_present("json") is True
    assert module_present("no_such_module_anywhere") is False


def test_hub_weights_present_checks_the_cache(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(probes, "_HUB_CACHE", tmp_path)
    assert hub_weights_present("BAAI/bge-small-en-v1.5") is False
    (tmp_path / "models--BAAI--bge-small-en-v1.5").mkdir()
    assert hub_weights_present("BAAI/bge-small-en-v1.5") is True


async def test_ollama_tags_memoizes_one_answer(monkeypatch: Any) -> None:
    calls: list[str] = []

    def fake_probe(base_url: str) -> set[str] | None:
        calls.append(base_url)
        return {"qwen3-embedding:4b"}

    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", fake_probe)
    monkeypatch.setattr("corpus_kb._setup.setup_common.embedding_base_url", lambda: "http://x")
    first = await _ollama_tags("http://x")
    second = await _ollama_tags("http://x")
    assert first == {"qwen3-embedding:4b"}
    assert second == first
    assert calls == ["http://x"]


async def test_ollama_server_row_uses_the_caller_answer(monkeypatch: Any) -> None:
    ctx = _ctx()
    ctx.ollama_ok = True
    assert await probes.probe_ollama_server(ctx) == PRESENT
    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", lambda _url: None)
    assert await probes.probe_ollama_server(_ctx()) == MISSING


async def test_ollama_model_row_answers_from_the_tags(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "corpus_kb._setup.setup_common.ollama_present_models",
        lambda _url: {"qwen3-embedding:4b"},
    )
    assert await probes.probe_ollama_model(_ctx(), "qwen3-embedding:4b") == PRESENT
    assert await probes.probe_ollama_model(_ctx(), "qwen3:4b") == MISSING
    probes._tags_cache = None
    probes._tags_answered = False
    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", lambda _url: None)
    assert await probes.probe_ollama_model(_ctx(), "qwen3-embedding:4b") == MISSING


async def test_pull_probe_uses_the_configured_base_url(monkeypatch: Any) -> None:
    """The configured embedding.base_url decides (not the shipped default)."""
    seen: list[str] = []

    def fake_models(base_url: str) -> set[str] | None:
        seen.append(base_url)
        return {"qwen3-embedding:4b"}

    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", fake_models)
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.shutil.which", lambda _n: "/usr/bin/ollama"
    )
    config: dict[str, object] = {"embedding": {"base_url": "http://127.0.0.1:9999"}}
    blocked, note = await probes.ollama_pull_blocked("qwen3-embedding:4b", config)
    assert (blocked, note) == (False, "")
    assert seen == ["http://127.0.0.1:9999"]


async def test_pull_probe_blocks_on_a_configured_url_miss(monkeypatch: Any) -> None:
    """Fail-safe direction holds: no server answer at the configured URL blocks."""
    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", lambda _u: None)
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.shutil.which", lambda _n: "/usr/bin/ollama"
    )
    config: dict[str, object] = {"embedding": {"base_url": "http://127.0.0.1:9999"}}
    blocked, note = await probes.ollama_pull_blocked("qwen3-embedding:4b", config)
    assert blocked is True
    assert "Start Ollama" in note


async def test_pull_probe_loads_the_runtime_config_when_none(monkeypatch: Any) -> None:
    """With no config argument, the runtime config (env overrides included) decides."""
    seen: list[str] = []

    def fake_models(base_url: str) -> set[str] | None:
        seen.append(base_url)
        return {"qwen3-embedding:4b"}

    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", fake_models)
    monkeypatch.setattr(
        "corpus_kb.config.load_config",
        lambda: {"embedding": {"base_url": "http://from-config:1234"}},
    )
    blocked, _note = await probes.ollama_pull_blocked("qwen3-embedding:4b")
    assert blocked is False
    assert seen == ["http://from-config:1234"]


def test_import_of_the_table_makes_zero_probe_calls() -> None:
    """Law 1: importing the table costs data only — no probe ever fires.

    The proof runs in a fresh interpreter: import the package, build
    every row, then check the one observable probe side effect (the
    Ollama tags memo) still shows no probe answered.
    """
    code = (
        "import corpus_kb.registry.capabilities as caps;"
        "from corpus_kb.registry.capabilities import probes as p;"
        "assert caps.all_rows(), 'rows must build at import';"
        "assert p._tags_answered is False, 'a probe fired at import';"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr


async def test_hf_and_extra_probes(monkeypatch: Any) -> None:
    monkeypatch.setattr(probes, "_HUB_CACHE", Path("no-such-cache-dir-here"))
    assert await probes.probe_hf_weights(_ctx(), "BAAI/bge-small-en-v1.5") == MISSING
    monkeypatch.setattr(probes, "_HUB_CACHE", Path(__file__).parent)  # exists; no model dirs
    assert await probes.probe_hf_weights(_ctx(), "BAAI/bge-small-en-v1.5") == MISSING
    assert await probes.probe_extra(_ctx(), "json") == PRESENT
    assert await probes.probe_extra(_ctx(), "no_such_module_anywhere") == MISSING


async def test_spacy_and_weight_set_probes(monkeypatch: Any) -> None:
    monkeypatch.setattr(probes, "_HUB_CACHE", Path(__file__).parent)
    assert await probes.probe_spacy_model(_ctx()) in (PRESENT, MISSING)
    assert probes.probe_spacy_present_sync() in (True, False)
    assert await probes.probe_docling_models(_ctx()) == MISSING
    assert await probes.probe_paddle_models(_ctx()) == MISSING
    assert await probes.probe_libmagic(_ctx()) in (PRESENT, MISSING)
    assert await probes.probe_torch(_ctx()) in (PRESENT, MISSING)


async def test_gpu_and_binary_probes(monkeypatch: Any) -> None:
    monkeypatch.setattr("corpus_kb.registry.capabilities.probes.shutil.which", lambda n: None)
    assert await probes.probe_gpu(_ctx()) == MISSING
    assert await probes_system.probe_binary(_ctx(), "cosign") == MISSING
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.shutil.which", lambda n: "/usr/bin/" + n
    )
    assert await probes.probe_gpu(_ctx()) == PRESENT
    assert await probes_system.probe_binary(_ctx(), "cosign") == PRESENT


async def test_duckdb_file_probe(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.chdir(tmp_path)
    assert await probe_duckdb_file(_ctx({"database": {"connection_string": ""}})) == MISSING
    assert (
        await probe_duckdb_file(_ctx({"database": {"connection_string": "postgres://x"}}))
        == MISSING
    )
    duckdb: types.ModuleType = pytest.importorskip("duckdb")
    junk = tmp_path / "junk.duckdb"
    junk.write_bytes(b"not-a-database")
    junk_dsn = "duckdb:///junk.duckdb"
    # A corrupt file answers missing (the probe never raises).
    assert await probe_duckdb_file(_ctx({"database": {"connection_string": junk_dsn}})) == MISSING
    store = tmp_path / "corpus.duckdb"
    con = duckdb.connect(str(store))
    con.close()
    dsn = "duckdb:///corpus.duckdb"
    # A valid file without the migration marker (a crashed half setup
    # run) counts as missing, never as reused.
    assert await probe_duckdb_file(_ctx({"database": {"connection_string": dsn}})) == MISSING
    con = duckdb.connect(str(store))
    con.execute(
        "CREATE TABLE schema_migrations (filename VARCHAR, applied_at TIMESTAMPTZ DEFAULT now())"
    )
    con.close()
    assert await probe_duckdb_file(_ctx({"database": {"connection_string": dsn}})) == PRESENT


async def test_duckdb_extension_probe_real(tmp_path: Path) -> None:
    duckdb: Any = pytest.importorskip("duckdb")
    ctx = _ctx()
    assert await probes_system.probe_duckdb_extension(ctx, "fts") in (PRESENT, MISSING)
    con = duckdb.connect(str(tmp_path / "x.duckdb"))
    con.close()
    assert await probes_system.probe_duckdb_extension(ctx, "definitely_missing_ext") == MISSING


async def test_postgres_server_probe_needs_a_dsn() -> None:
    assert await probes_system.probe_postgres_server(_ctx()) == MISSING


async def test_docker_probes_answer_missing_without_docker(monkeypatch: Any) -> None:
    monkeypatch.setattr("corpus_kb.registry.capabilities.probes.shutil.which", lambda n: None)
    assert await probes_system.probe_postgres_image(_ctx()) == MISSING
    assert await probes_system.probe_docker_compose(_ctx()) == MISSING
    assert POSTGRES_IMAGE.startswith("ghcr.io/")


async def test_live_server_probe_answers_missing_on_a_dead_port() -> None:
    config: dict[str, object] = {"server": {"socket_port": 59999}, "database": {}}
    assert await probes_system.probe_live_server(_ctx(config)) == MISSING


def test_browser_tab_and_launchd_and_engine_probes(tmp_path: Path, monkeypatch: Any) -> None:
    assert _run(probes_system.probe_browser_tab(_ctx())) == MISSING
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path))
    assert _run(probes_system.probe_plugin_engine(_ctx())) == MISSING
    (tmp_path / "engine").mkdir()
    assert _run(probes_system.probe_plugin_engine(_ctx())) == PRESENT
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path))
    assert _run(probes_system.probe_launchd_daemon(_ctx())) == MISSING


# ---------------------------------------------------------------------------
# The row provisions (pip paths, honest notes).
# ---------------------------------------------------------------------------


def test_pip_install_reports_the_failure_paths(monkeypatch: Any) -> None:
    from corpus_kb.registry.capabilities import row_provisions

    def boom(args: Any, **_k: Any) -> Any:
        raise OSError("no pip")

    monkeypatch.setattr(row_provisions.subprocess, "run", boom)
    result = row_provisions.pip_install(["pip", "install", "x"])
    assert result.ok is False
    assert "pip could not run" in result.note

    def timeout(args: Any, **_k: Any) -> Any:
        raise row_provisions.subprocess.TimeoutExpired(cmd="pip", timeout=1)

    monkeypatch.setattr(row_provisions.subprocess, "run", timeout)
    result = row_provisions.pip_install(["pip", "install", "x"], progress="working...")
    assert result.ok is False
    assert "re-run" in result.note

    def fail(args: Any, **_k: Any) -> Any:
        return type("R", (), {"returncode": 1})()

    monkeypatch.setattr(row_provisions.subprocess, "run", fail)
    result = row_provisions.pip_install(["pip", "install", "x"])
    assert result.ok is False
    assert "pip failed" in result.note


def test_extra_install_and_torch_notes(monkeypatch: Any, capsys: Any) -> None:
    from corpus_kb.registry.capabilities import row_provisions

    def ok(args: Any, **_k: Any) -> Any:
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(row_provisions.subprocess, "run", ok)
    result = row_provisions.extra_install_result("duckdb")
    assert result.ok is True
    assert "[duckdb]" in result.note
    result = row_provisions.torch_install_result()
    assert result.ok is True
    assert "torch installed." in result.note
    assert "Installing torch" in capsys.readouterr().out


def test_note_result_and_backend_rows() -> None:
    from corpus_kb.registry.capabilities.base import note_result

    note = note_result("nothing happened")
    assert note.ok is False
    assert note.note == "nothing happened"
