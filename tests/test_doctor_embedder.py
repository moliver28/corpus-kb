"""Doctor embedder_check branch tests (pure functions; no Postgres).

The check moved to ``corpus_kb._setup.doctor_embedder`` at the size
ratchet's direction. The Postgres-gated module keeps its own tests;
these pin the width-guard and exception branches directly.
"""

from __future__ import annotations

from typing import Any

from corpus_kb._setup import doctor_research as dr
from corpus_kb._setup.doctor_embedder import embedder_check


def test_fails_on_unsupported_research_width() -> None:
    config = {
        "embedding": {"provider": "ollama", "model": "qwen3-embedding:4b"},
        "research": {"embedder": {"dimensions": 999}},
    }
    check = embedder_check(config, pgml_installed=None)
    assert check.status == dr.STATUS_FAIL
    assert "999" in check.detail
    assert "research.embedder.dimensions: 2560" in check.fix


def test_ollama_non_numeric_dimensions_falls_to_zero() -> None:
    config = {
        "embedding": {
            "provider": "ollama",
            "model": "qwen3-embedding:4b",
            "dimensions": "not-a-number",
        },
        "research": {"embedder": {"dimensions": 1024}},
    }
    check = embedder_check(config, pgml_installed=None)
    assert check.status == dr.STATUS_WARN
    # The except path zeroes emb_dims, so the unset-width WARN answers.
    assert "embedding.dimensions is not set" in check.detail


def test_tail_exception_keeps_the_configured_width() -> None:
    config: dict[str, Any] = {
        "embedding": {
            "provider": "pgml",
            "model": "pgml",
            "dimensions": "not-a-number",
        },
        "research": {"embedder": {"dimensions": 1024}},
    }
    check = embedder_check(config, pgml_installed=None)
    assert check.status == dr.STATUS_OK
    assert check.embedding_dimensions == 1024


def test_llamacpp_missing_files_warn() -> None:
    config = {
        "embedding": {
            "provider": "llamacpp",
            "model": "qwen3-embedding:4b",
            "llamacpp_dll_dir": "",
            "llamacpp_model_path": "",
        },
        "research": {"embedder": {"dimensions": 1024}},
    }
    check = embedder_check(config, pgml_installed=None)
    assert check.status == dr.STATUS_WARN
    assert "runtime directory" in check.detail


def test_llamacpp_ok_when_files_present(tmp_path: Any) -> None:
    dll_dir = tmp_path / "llamacpp"
    dll_dir.mkdir()
    model = tmp_path / "qwen3-embedding-4b.gguf"
    model.write_bytes(b"gguf")
    config = {
        "embedding": {
            "provider": "llamacpp",
            "model": "qwen3-embedding:4b",
            "llamacpp_dll_dir": str(dll_dir),
            "llamacpp_model_path": str(model),
        },
        "research": {"embedder": {"dimensions": 1024}},
    }
    check = embedder_check(config, pgml_installed=None)
    assert check.status == dr.STATUS_OK
    assert "runtime files present" in check.detail


def test_pgml_absent_warn_fires_only_for_the_pgml_provider() -> None:
    """Regression: the pgml-absent WARN must not fire for other providers.

    The round-2 decomposition dropped develop's provider guard and every
    provider warned once pgml_installed was False (CI run 50296014514,
    ubuntu leg). ollama must answer OK; pgml must answer WARN.
    """
    ollama_cfg = {
        "embedding": {
            "provider": "ollama",
            "model": "qwen3-embedding:4b",
            "dimensions": 2560,
        },
        "research": {"embedder": {"dimensions": 1024}},
    }
    assert embedder_check(ollama_cfg, pgml_installed=False).status == dr.STATUS_OK

    pgml_cfg = {
        "embedding": {"provider": "pgml", "model": "pgml"},
        "research": {"embedder": {"dimensions": 1024}},
    }
    pgml = embedder_check(pgml_cfg, pgml_installed=False)
    assert pgml.status == dr.STATUS_WARN
    assert "pgml extension is absent" in pgml.detail
