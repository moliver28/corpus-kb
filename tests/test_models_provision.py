"""The ``corpus-kb models`` provisioning tests (perf program W1-d).

Offline-forced: every pull and lazy self-provision path runs against
fakes (no network, no Ollama, no hub), so the honest offline notes, the
``installer.ml_pull`` off-switch, and import-cache invalidation semantics
are the asserted outcome.
"""

from __future__ import annotations

import importlib

import pytest

from corpus_kb.models import lazy as models_lazy
from corpus_kb.models import ops as models_ops
from corpus_kb.tools import models_tools

# ---------------------------------------------------------------------------
# models_pull
# ---------------------------------------------------------------------------


async def test_pull_without_target_is_the_idle_outcome() -> None:
    result = await models_tools.models_pull(None, {}, target="")
    assert result["status"] == "idle"
    assert "Nothing was downloaded" in str(result["notes"])


async def test_pull_unknown_target_names_the_list_command(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await models_tools.models_pull(None, {}, target="does-not-exist")
    assert result["status"] == "unknown_target"
    assert "models list" in str(result["notes"])


async def test_pull_offline_degrades_honestly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline(target: str, hf_repo: str | None = None) -> tuple[str, str, str]:
        return (
            "offline",
            "ollama",
            "Ollama could not pull qwen3-embedding:4b. The download resumes"
            " from its cache; re-run the same command.",
        )

    monkeypatch.setattr(models_ops, "pull_model", offline)
    result = await models_tools.models_pull(None, {}, target="embedding")
    assert result["status"] == "offline"
    assert "resumes" in str(result["notes"])


async def test_pull_refuses_when_no_server_answers_and_binary_sits_on_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Law 3 (worked case Ollama): a pull never auto-starts the app."""
    pulls: list[list[str]] = []

    monkeypatch.setattr("corpus_kb._setup.setup_common.ollama_present_models", lambda _url: None)
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.shutil.which", lambda _name: "/usr/bin/ollama"
    )

    def fake_run(cmd: list[str], **_k: object) -> object:
        pulls.append(list(cmd))
        raise AssertionError("the pull subprocess must never run")

    monkeypatch.setattr(models_ops.subprocess, "run", fake_run)
    status, note = await models_ops._pull_ollama("qwen3-embedding:4b")
    assert status == "offline"
    assert "Start Ollama" in note
    assert "corpus-kb models pull qwen3-embedding:4b" in note
    assert pulls == []


async def test_pull_runs_when_the_tags_probe_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A present server means the pull path is unchanged."""
    pulls: list[list[str]] = []

    monkeypatch.setattr(
        "corpus_kb._setup.setup_common.ollama_present_models", lambda _url: {"qwen3-embedding:4b"}
    )

    class FakeResult:
        returncode = 0

    def fake_run(cmd: list[str], **_k: object) -> object:
        pulls.append(list(cmd))
        return FakeResult()

    monkeypatch.setattr(models_ops.subprocess, "run", fake_run)
    status, note = await models_ops._pull_ollama("qwen3-embedding:4b")
    assert status == "success"
    assert pulls == [["ollama", "pull", "qwen3-embedding:4b"]]
    assert "pulled" in note


async def test_pull_latechunk_installs_extra_then_configured_weights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W2-c: the latechunk pull provisions the extra AND the model's HF twin."""
    calls: list[tuple[str, str]] = []

    async def extra_ok(target: str) -> tuple[str, str]:
        calls.append(("extra", target))
        return ("success", "installed the [latechunk] extra through pip.")

    async def hf_ok(target: str) -> tuple[str, str]:
        calls.append(("hf", target))
        return ("success", f"pulled {target} into the HuggingFace hub cache.")

    monkeypatch.setattr(models_ops, "_pull_extra", extra_ok)
    monkeypatch.setattr(models_ops, "_pull_hf", hf_ok)
    config = {"embedding": {"model": "qwen3-embedding:4b"}}
    result = await models_tools.models_pull(None, config, target="latechunk")
    assert result["status"] == "success"
    assert ("extra", "latechunk") in calls
    assert ("hf", "Qwen/Qwen3-Embedding-4B") in calls, (
        "the configured embedding model's HF twin must be provisioned"
    )


async def test_pull_latechunk_weights_failure_degrades_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def extra_ok(target: str) -> tuple[str, str]:
        return ("success", "installed the [latechunk] extra through pip.")

    async def hf_offline(target: str) -> tuple[str, str]:
        return ("offline", "the weights download failed: no network")

    monkeypatch.setattr(models_ops, "_pull_extra", extra_ok)
    monkeypatch.setattr(models_ops, "_pull_hf", hf_offline)
    result = await models_tools.models_pull(
        None, {"embedding": {"model": "qwen3-embedding:4b"}}, target="latechunk"
    )
    assert result["status"] == "offline"
    assert "weights download failed" in str(result["notes"])


async def test_pull_latechunk_unknown_model_notes_the_inactive_twin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def extra_ok(target: str) -> tuple[str, str]:
        return ("success", "installed the [latechunk] extra through pip.")

    monkeypatch.setattr(models_ops, "_pull_extra", extra_ok)
    result = await models_tools.models_pull(
        None, {"embedding": {"model": "nomic-embed-text"}}, target="latechunk"
    )
    assert result["status"] == "success"
    assert "stays inactive" in str(result["notes"])


# ---------------------------------------------------------------------------
# The lazy first-use hook
# ---------------------------------------------------------------------------


async def test_lazy_hook_pulls_once_then_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def offline(target: str, hf_repo: str | None = None) -> tuple[str, str, str]:
        calls.append(target)
        return "offline", "hf", "the weights download failed: offline"

    monkeypatch.setattr(models_ops, "pull_model", offline)
    models_lazy.reset_attempts()
    provisioned, note = await models_lazy.ensure_once("gliner")
    assert not provisioned
    assert "failed" in note
    provisioned2, note2 = await models_lazy.ensure_once("gliner")
    assert not provisioned2
    assert calls == ["gliner"]  # ONE attempt per process
    assert "models pull gliner" in note2
    models_lazy.reset_attempts()


async def test_lazy_hook_success(monkeypatch: pytest.MonkeyPatch) -> None:
    async def works(target: str, hf_repo: str | None = None) -> tuple[str, str, str]:
        return "success", "hf", "pulled"

    monkeypatch.setattr(models_ops, "pull_model", works)
    models_lazy.reset_attempts()
    provisioned, note = await models_lazy.ensure_once("relex")
    assert provisioned
    assert note == "pulled"
    models_lazy.reset_attempts()


# ---------------------------------------------------------------------------
# First-use extraction honesty (the ml fallback names the models command)
# ---------------------------------------------------------------------------


async def test_ml_fallback_notes_the_models_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the [ml] extra, the ml backend degrades and names the pull."""
    from corpus_kb.extraction import gliner_backend, relex_backend
    from corpus_kb.ontology import Ontology
    from corpus_kb.tools.ingest_extract import extract_with_fallback
    from corpus_kb.utils.models import Chunk

    # Fake the absence at the lazy-import seams: the host may have the [ml]
    # extra installed (and the weights cached), and this test pins the
    # bare-install contract, not the host's package set.
    def _missing(name: str) -> object:
        def _raise() -> object:
            raise ModuleNotFoundError(f"No module named {name!r}")

        return _raise

    monkeypatch.setattr(gliner_backend, "import_gliner2", _missing("gliner2"))
    monkeypatch.setattr(relex_backend, "import_gliner", _missing("gliner"))

    ontology = Ontology.model_validate(
        {
            "entity_types": ["Person"],
            "relation_types": ["Person wrote Person"],
        }
    )
    chunks = [
        Chunk(
            chunk_id="c1",
            document_id="d1",
            chunk_index=0,
            text="Ada wrote code.",
            source_type="text",
        )
    ]
    config: dict[str, object] = {"extraction": {"backend": "ml"}}
    _entities, _relations, extractor_id, stats = await extract_with_fallback(
        chunks, ontology, "d1", config, pool=None
    )
    assert extractor_id.startswith("regex")
    joined = " | ".join(stats.notes)
    assert "models pull ml" in joined
    assert "models pull gliner" in joined
    assert "nothing downloaded" in joined


# ---------------------------------------------------------------------------
# The provision wiring: installer.ml_pull gates every download
# ---------------------------------------------------------------------------


async def test_ml_provision_note_never_downloads_when_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shipped default (ml_pull false) names commands; nothing downloads."""
    from corpus_kb.models import lazy as lazy_module

    async def forbidden(target: str) -> tuple[bool, str]:
        raise AssertionError(f"must not provision {target} when ml_pull is false")

    monkeypatch.setattr(lazy_module, "ensure_once", forbidden)
    note = await lazy_module.ml_provision_note({"extraction": {"backend": "ml"}})
    assert "nothing downloaded" in note
    assert "models pull ml" in note
    assert "models pull gliner" in note
    note2 = await lazy_module.ml_provision_note({"installer": {"ml_pull": False}})
    assert "nothing downloaded" in note2


async def test_ml_provision_note_installs_extra_then_weights_when_opted_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.models import lazy as lazy_module

    calls: list[str] = []

    async def works(target: str) -> tuple[bool, str]:
        calls.append(target)
        return True, f"installed {target}"

    monkeypatch.setattr(lazy_module, "ensure_once", works)
    note = await lazy_module.ml_provision_note({"installer": {"ml_pull": True}})
    assert calls == ["ml", "gliner"]  # the extra first, then the weights
    assert "provisioned" in note


async def test_ml_provision_note_reports_an_unfinished_provision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.models import lazy as lazy_module

    async def extra_ok_weights_fail(target: str) -> tuple[bool, str]:
        return (True, "installed") if target == "ml" else (False, "offline")

    monkeypatch.setattr(lazy_module, "ensure_once", extra_ok_weights_fail)
    note = await lazy_module.ml_provision_note({"installer": {"ml_pull": True}})
    assert "did not finish" in note
    assert "offline" in note


async def test_ml_provision_invalidates_import_caches_on_partial_extra_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial success (ml installed, gliner failed) MUST still invalidate import caches.

    pip mutated site-packages as soon as ``ml`` succeeded; refreshing finder
    caches immediately lets ``gliner`` see ``huggingface_hub`` AND prevents a
    stale finder cache when the second step fails offline.
    """
    from corpus_kb.models import lazy as lazy_module

    events: list[str] = []

    async def extra_ok_weights_fail(target: str) -> tuple[bool, str]:
        events.append(f"ensure:{target}")
        return (True, "installed") if target == "ml" else (False, "offline")

    monkeypatch.setattr(lazy_module, "ensure_once", extra_ok_weights_fail)
    monkeypatch.setattr(importlib, "invalidate_caches", lambda: events.append("invalidate"))
    note = await lazy_module.ml_provision_note({"installer": {"ml_pull": True}})
    assert "did not finish" in note
    assert events == ["ensure:ml", "invalidate", "ensure:gliner"]

    # When ml itself failed, site-packages did not change: no cache invalidation.
    events.clear()

    async def extra_fail(target: str) -> tuple[bool, str]:
        events.append(f"ensure:{target}")
        return False, "offline"

    monkeypatch.setattr(lazy_module, "ensure_once", extra_fail)
    await lazy_module.ml_provision_note({"installer": {"ml_pull": True}})
    assert "invalidate" not in events


async def _ml_fallback(config: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> str:
    """Drive extract_with_fallback with a forced ImportError ml rung.

    The first build (the ml rung) raises the gliner2 ImportError; later
    rungs raise a marker-free ImportError, so the provision wiring fires
    exactly once — the shape a bare install produces.
    """
    import corpus_kb.tools.ingest_extract as ingest_extract
    from corpus_kb.ontology import Ontology
    from corpus_kb.utils.models import Chunk

    builds: list[int] = []

    def fail(config: dict[str, object], pool: object = None, **_kw: object) -> object:
        builds.append(1)
        if len(builds) == 1:
            raise ImportError("No module named 'gliner2'")
        raise ImportError("No module named 'langextract'")

    monkeypatch.setattr(ingest_extract, "create_extractor", fail)
    ontology = Ontology.model_validate(
        {
            "entity_types": ["Person"],
            "relation_types": ["Person wrote Person"],
        }
    )
    chunks = [
        Chunk(
            chunk_id="c1",
            document_id="d1",
            chunk_index=0,
            text="Ada wrote code.",
            source_type="text",
        )
    ]
    _entities, _relations, _extractor_id, stats = await ingest_extract.extract_with_fallback(
        chunks, ontology, "d1", config, pool=None
    )
    return " | ".join(stats.notes)


async def test_extract_fallback_wires_the_hook_and_respects_the_off_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ml_pull false: the note records the skipped provision (no downloads)."""
    from corpus_kb.models import lazy as lazy_module

    async def forbidden(target: str) -> tuple[bool, str]:
        raise AssertionError(f"must not provision {target} when ml_pull is false")

    monkeypatch.setattr(lazy_module, "ensure_once", forbidden)
    notes = await _ml_fallback({"extraction": {"backend": "ml"}}, monkeypatch)
    assert "nothing downloaded" in notes
    assert "models pull ml" in notes


async def test_extract_fallback_provisions_once_when_opted_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ml_pull true: ONE attempt installs the extra and pulls the weights."""
    from corpus_kb.models import lazy as lazy_module

    calls: list[str] = []

    async def works(target: str) -> tuple[bool, str]:
        calls.append(target)
        return True, "installed"

    monkeypatch.setattr(lazy_module, "ensure_once", works)
    notes = await _ml_fallback(
        {"extraction": {"backend": "ml"}, "installer": {"ml_pull": True}},
        monkeypatch,
    )
    assert calls == ["ml", "gliner"]
    assert "provisioned" in notes


# ---------------------------------------------------------------------------
# Strings match behavior: setup's skip note names the same commands
# ---------------------------------------------------------------------------


def test_setup_skip_note_and_ingest_note_name_the_same_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio

    from corpus_kb._setup.setup_stack import setup_pull_weights
    from corpus_kb.models.lazy import ml_provision_note

    rc = setup_pull_weights(apply=False, config={"installer": {"ml_pull": False}})
    out = capsys.readouterr().out
    assert rc == 0
    assert "models pull ml" in out
    assert "self-provision" not in out  # the withdrawn claim stays withdrawn
    note = asyncio.run(ml_provision_note({"installer": {"ml_pull": False}}))
    assert "models pull ml" in note
    assert "nothing downloaded" in note


def test_setup_pull_weights_on_branch_reaches_the_weight_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """installer.ml_pull: true with apply=True reaches install_extraction_weights.

    The declined confirmation prints the plain skip and downloads
    nothing; a missing hub prints the [ml] remedy. The OFF branch keeps
    printing the self-provision note (pinned above).
    """
    from corpus_kb._setup import setup_stack
    from corpus_kb.registry.capabilities import provisions

    ml_pull_on = {"installer": {"ml_pull": True}}

    # Declined confirmation: no download, plain skip line.
    monkeypatch.setattr("corpus_kb._setup.install.confirm", lambda _step: False)
    rc = setup_stack.setup_pull_weights(apply=True, config=ml_pull_on)
    out = capsys.readouterr().out
    assert rc == 0
    # With the [ml] extra installed the declined prompt prints the plain
    # skip; on an extras-less CI the hub check fires first and prints the
    # honest remedy. Both mean the same thing: nothing downloaded.
    assert "Skipped." in out or "Skipped: huggingface_hub not installed" in out
    assert "models pull ml" not in out

    # Missing hub: the honest remedy names the [ml] extra.
    class _FakeImportlib:
        @staticmethod
        def import_module(name: str) -> object:
            assert name == "huggingface_hub"
            raise ImportError("no hub")

    monkeypatch.setattr(provisions, "importlib", _FakeImportlib)
    rc = setup_stack.setup_pull_weights(apply=True, config=ml_pull_on)
    out = capsys.readouterr().out
    assert rc == 0
    assert "huggingface_hub not installed" in out and "[ml]" in out
