"""The ``models.ops`` provider paths (W1-d), forced offline.

Every provider branch runs against faked seams (``subprocess.run``, the
hub import, the cache probe, ``Path.home``), so the honest offline notes
and the per-provider dispatch are the asserted outcome — no network, no
Ollama, no hub.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from corpus_kb.models import ops as models_ops
from corpus_kb.models.registry import spec_for


def _fake_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int | None = None,
    stdout: str = "",
    raise_oserror: bool = False,
) -> list[dict[str, Any]]:
    """Swap the global ``subprocess.run`` the ops module reaches through."""
    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        calls.append({"argv": argv, **kwargs})
        if raise_oserror:
            raise OSError("no such binary")
        return SimpleNamespace(returncode=returncode, stdout=stdout)

    monkeypatch.setattr(models_ops.subprocess, "run", fake_run)
    return calls


async def test_ollama_tags_swallows_a_missing_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("no such binary")

    monkeypatch.setattr(models_ops.subprocess, "Popen", _missing)
    assert await models_ops._ollama_tags() == set()


async def test_ollama_tags_parses_the_name_column(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeProc:
        def communicate(self) -> tuple[str, str]:
            return "NAME ID\nqwen3-embedding:4b   abc\n\nqwen3:4b  def\n", ""

        def kill(self) -> None:
            pass

    monkeypatch.setattr(models_ops.subprocess, "Popen", lambda *_a, **_kw: _FakeProc())
    tags = await models_ops._ollama_tags()
    assert tags == {"qwen3-embedding:4b", "qwen3:4b"}


async def test_ollama_tags_returns_empty_on_grandchild_pipe_hang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeout kills the child and bounds waiting even if a grandchild holds the pipe."""
    import threading
    import time

    release = threading.Event()
    killed: list[bool] = []

    class _HangingPipeProc:
        def communicate(self) -> tuple[str, str]:
            # Simulates a grandchild inheriting stdout: blocks even after kill().
            release.wait(timeout=5.0)
            return "", ""

        def kill(self) -> None:
            killed.append(True)

    monkeypatch.setattr(models_ops.subprocess, "Popen", lambda *_a, **_kw: _HangingPipeProc())
    monkeypatch.setattr(models_ops, "_OLLAMA_LIST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(models_ops, "_OLLAMA_LIST_KILL_GRACE_S", 0.05)

    start = time.monotonic()
    tags = await models_ops._ollama_tags()
    elapsed = time.monotonic() - start
    release.set()

    assert tags == set()
    assert killed == [True]
    assert elapsed < 1.5


async def test_installed_ids_sees_hf_weights_in_the_hub_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "huggingface_hub":
            return object()  # non-None: the marker probe passes
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    async def no_tags() -> set[str]:
        return set()

    monkeypatch.setattr(models_ops, "_ollama_tags", no_tags)
    hub = tmp_path / ".cache" / "huggingface" / "hub"
    hub.mkdir(parents=True)
    (hub / "models--fastino--gliner2-large-v1").mkdir()
    present = await models_ops.installed_ids()
    assert "gliner" in present
    assert "relex" not in present  # its cache folder is absent


async def test_installed_ids_sees_the_latechunk_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_tags() -> set[str]:
        return set()

    monkeypatch.setattr(models_ops, "_ollama_tags", no_tags)
    monkeypatch.setattr(models_ops, "_extra_installed", lambda probe: probe == "transformers")
    present = await models_ops.installed_ids()
    assert "latechunk" in present


async def test_pull_ollama_success_note(monkeypatch: pytest.MonkeyPatch) -> None:
    # Hermetic on armed and bare machines: the Law 3 probe reads faked
    # seams (the tags HTTP call and the binary lookup), never the host.
    monkeypatch.setattr(
        "corpus_kb._setup.setup_common.ollama_present_models", lambda _url: {"qwen3-embedding:4b"}
    )
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.shutil.which", lambda _name: "/usr/bin/ollama"
    )
    _fake_run(monkeypatch, returncode=0)
    status, note = await models_ops._pull_ollama("qwen3-embedding:4b")
    assert status == "success"
    assert "pulled qwen3-embedding:4b" in note
    assert "digest-verified" in note


async def test_pull_ollama_offline_note(monkeypatch: pytest.MonkeyPatch) -> None:
    # No server answers AND no binary on PATH: the Law 3 fail-safe does
    # not fire, the pull runs, and the honest offline note comes back.
    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", lambda _url: None)
    monkeypatch.setattr("corpus_kb.registry.capabilities.probes.shutil.which", lambda _name: None)
    _fake_run(monkeypatch, raise_oserror=True)
    status, note = await models_ops._pull_ollama("qwen3-embedding:4b")
    assert status == "offline"
    assert "resumes from its cache" in note


class _FakeHub:
    """Hub double: records snapshot downloads, or fails on demand."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.downloaded: list[str] = []

    def snapshot_download(self, repo: str) -> None:
        if self.error is not None:
            raise self.error
        self.downloaded.append(repo)


def _patch_hub_module(monkeypatch: pytest.MonkeyPatch, hub: Any) -> None:
    real_import = importlib.import_module

    def fake_import(name: str) -> Any:
        if name == "huggingface_hub":
            return hub
        return real_import(name)

    monkeypatch.setattr(models_ops.importlib, "import_module", fake_import)


async def test_pull_hf_success_note(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _FakeHub()
    _patch_hub_module(monkeypatch, hub)
    status, note = await models_ops._pull_hf("fastino/gliner2-large-v1")
    assert status == "success"
    assert "HuggingFace hub cache" in note
    assert hub.downloaded == ["fastino/gliner2-large-v1"]


async def test_pull_hf_missing_hub_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_hub(name: str) -> Any:
        raise ImportError(f"no module named {name}")

    monkeypatch.setattr(models_ops.importlib, "import_module", no_hub)
    status, note = await models_ops._pull_hf("fastino/gliner2-large-v1")
    assert status == "offline"
    assert "[ml] extra" in note


async def test_pull_hf_download_failure_is_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _FakeHub(error=OSError("network down"))
    _patch_hub_module(monkeypatch, hub)
    status, note = await models_ops._pull_hf("fastino/gliner2-large-v1")
    assert status == "offline"
    assert "weights download failed" in note


async def test_pull_extra_success_and_pip_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_run(monkeypatch, returncode=0)
    status, note = await models_ops._pull_extra("latechunk")
    assert status == "success"
    assert "[latechunk] extra through pip" in note

    _fake_run(monkeypatch, returncode=1)
    status, note = await models_ops._pull_extra("latechunk")
    assert status == "offline"
    assert "could not install" in note


async def test_pull_extra_missing_pip_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_run(monkeypatch, raise_oserror=True)
    status, _note = await models_ops._pull_extra("latechunk")
    assert status == "offline"


async def test_pull_model_dispatches_by_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    async def fake_ollama(target: str) -> tuple[str, str]:
        seen["ollama"] = target
        return "success", "ollama note"

    async def fake_hf(target: str) -> tuple[str, str]:
        seen["hf"] = target
        return "offline", "hf note"

    async def fake_extra(target: str) -> tuple[str, str]:
        seen["extra"] = target
        return "success", "extra note"

    monkeypatch.setattr(models_ops, "_pull_ollama", fake_ollama)
    monkeypatch.setattr(models_ops, "_pull_hf", fake_hf)
    monkeypatch.setattr(models_ops, "_pull_extra", fake_extra)

    status, provider, _ = await models_ops.pull_model("embedding")
    assert (status, provider) == ("success", "ollama")
    status, provider, _ = await models_ops.pull_model("gliner")
    assert (status, provider) == ("offline", "hf")
    status, provider, _ = await models_ops.pull_model("latechunk")
    assert (status, provider) == ("success", "extra")
    assert seen == {
        "ollama": "qwen3-embedding:4b",
        "hf": "fastino/gliner2-large-v1",
        "extra": "latechunk",
    }


async def test_use_model_reranker_adds_the_llama_server_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb import config as config_module

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("reranking:\n  model: old\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "load_config", lambda: {"embedding": {"dimensions": 2560}})
    status, model, note = await models_ops.use_model("reranker", cfg_file)
    assert status == "success"
    assert model == "qwen3-reranker:4b"
    assert "llama-server" in note
    text = cfg_file.read_text(encoding="utf-8")
    assert "model: qwen3-reranker:4b" in text


def test_model_slot_refuses_a_kind_without_a_config_slot() -> None:
    spec = spec_for("gliner")
    assert spec is not None
    with pytest.raises(ValueError, match="no config slot"):
        models_ops._model_slot(spec)


def test_spec_for_matches_a_provider_tag() -> None:
    """The registry lookup accepts the Ollama tag, not only the id."""
    spec = spec_for("qwen3:4b")
    assert spec is not None
    assert spec.id == "llm"
