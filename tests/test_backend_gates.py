"""Backend-gate tests (parity program PR-6: G09, G16-G20).

Covers ``corpus_kb.backend_gates.backend_key_errors``: the moved
Postgres-only refusals keep their byte-identical texts, the five
``retrieval.hnsw`` keys refuse under duckdb only when the raw user file
tunes them off the shipped defaults, and both mirror directions refuse
explicitly chosen keys. The load_config pass-through test proves the
explicit-set rules fire AT LOAD.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
import yaml

from corpus_kb.backend_gates import (
    DUCKDB_GRAPH_BACKEND_ON_POSTGRES_ERROR,
    GRAPH_BACKEND_POSTGRES_ON_DUCKDB_ERROR,
    HNSW_GATE_KEYS,
    HNSW_ON_DUCKDB_ERROR,
    QA_CONTEXT_FTS_ON_DUCKDB_ERROR,
    VECTOR_INDEX_ON_DUCKDB_ERROR,
    VECTOR_TYPE_MISMATCH_ERROR,
    backend_key_errors,
)
from corpus_kb.config import (
    KNOWN_CORPUS_KB_ENV_VARS,
    backend_mix_errors,
    get_default_config,
    load_config,
)

# String bank literals copied from config.py BEFORE the PR-6 move
# (storage-portability program §11 rule 15): the moved rules must behave
# identically after the move, byte for byte.
AGE_TEXT = "Set database.backend to postgres, or remove the graph.backend setting."
PGML_EMBEDDER_TEXT = "PostgresML runs only on Postgres. The Ollama embedder will be used instead."
PGML_RERANKER_TEXT = (
    "PostgresML reranking runs only on Postgres. The Ollama reranker will be used instead."
)
PGML_EXTRACTION_TEXT = (
    "PostgresML extraction runs only on Postgres. The regex extractor will be used instead."
)

# Non-default values a raw file could tune each HNSW knob to.
HNSW_TUNED_VALUES: dict[str, object] = {
    "m": 8,
    "ef_construction": 64,
    "iterative_scan": "relaxed_order",
    "ef_search": 400,
    "max_scan_tuples": 10000,
}


def _backend_config(backend: str) -> dict[str, object]:
    """The default config with ``database.backend`` set to ``backend``."""
    config = get_default_config()
    database = cast(dict[str, object], config.setdefault("database", {}))
    database["backend"] = backend
    return config


def _duck_config() -> dict[str, object]:
    """A duckdb selection with no always-on misselection left selected.

    The shipped ``graph.backend: age`` default follows the engine when the
    operator never chose one (``_follow_graph_backend``), so a clean duck
    config carries ``graph.backend: duckdb`` at gate time.
    """
    config = _backend_config("duckdb")
    graph = cast(dict[str, object], config.setdefault("graph", {}))
    graph["backend"] = "duckdb"
    return config


def _pgml_config(backend: str) -> dict[str, object]:
    """A config with every always-on duckdb misselection present."""
    config = _duck_config() if backend == "duckdb" else _backend_config(backend)
    embedding = cast(dict[str, object], config.setdefault("embedding", {}))
    embedding["provider"] = "pgml"
    search = cast(dict[str, object], config.setdefault("search", {}))
    search["reranker"] = "pgml"
    extraction = cast(dict[str, object], config.setdefault("extraction", {}))
    extraction["backend"] = "pgml"
    return config


@pytest.fixture
def no_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear every mapped CORPUS_KB_* env var before each test."""
    for var in KNOWN_CORPUS_KB_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_hnsw_block_refused_under_duckdb() -> None:
    """A raw file that tunes one hnsw key gets the block-level refusal."""
    config = _duck_config()
    file_config: dict[str, object] = {"retrieval": {"hnsw": {"ef_search": 400}}}
    errors = backend_key_errors(config, file_config, "duckdb")
    assert HNSW_ON_DUCKDB_ERROR in errors


def test_hnsw_defaults_never_refuse() -> None:
    """No file tree, no hnsw block, or default values: no refusal ever."""
    config = _duck_config()
    assert backend_key_errors(config, None, "duckdb") == []
    assert backend_key_errors(config, {}, "duckdb") == []
    block_only: dict[str, object] = {"retrieval": {}}
    assert backend_key_errors(config, block_only, "duckdb") == []
    shipped_values: dict[str, object] = {
        "retrieval": {"hnsw": {"m": 16, "ef_construction": 128, "ef_search": 200}}
    }
    assert backend_key_errors(config, shipped_values, "duckdb") == []


@pytest.mark.parametrize("key", sorted(HNSW_GATE_KEYS))
def test_each_hnsw_key_triggers(key: str) -> None:
    """Each of the five hnsw keys pins its own G16-G20 refusal (G16-G20)."""
    config = _duck_config()
    file_config: dict[str, object] = {"retrieval": {"hnsw": {key: HNSW_TUNED_VALUES[key]}}}
    errors = backend_key_errors(config, file_config, "duckdb")
    assert errors == [HNSW_ON_DUCKDB_ERROR]


def test_duckdb_graph_backend_refused_under_postgres() -> None:
    """The mirror direction: a duck-only traversal choice under postgres."""
    config = _backend_config("postgres")
    tuned: dict[str, object] = {"graph": {"duckdb_graph_backend": "duckpgq"}}
    errors = backend_key_errors(config, tuned, "postgres")
    assert errors == [DUCKDB_GRAPH_BACKEND_ON_POSTGRES_ERROR]
    # The shipped default value is inert: the shipped YAMLs render it.
    shipped: dict[str, object] = {"graph": {"duckdb_graph_backend": "cte"}}
    assert backend_key_errors(config, shipped, "postgres") == []


def test_explicit_null_reads_back_as_the_default() -> None:
    """An explicit null is present but never a tuned-off-default choice.

    Both gated readers normalize null to the default (graph_factory's
    ``or "cte"``; the hnsw loader's ``_coerce_positive_int(None)``), so
    presence+difference must not fire on a null value (issue #592 item 3).
    """
    config = _backend_config("postgres")
    file_config: dict[str, object] = {"graph": {"duckdb_graph_backend": None}}
    assert backend_key_errors(config, file_config, "postgres") == []
    duck = _duck_config()
    hnsw_null: dict[str, object] = {"retrieval": {"hnsw": {"ef_search": None}}}
    assert backend_key_errors(duck, hnsw_null, "duckdb") == []


def test_graph_backend_postgres_refused_under_duckdb() -> None:
    """G09: an explicit postgres graph backend under the duckdb engine."""
    config = _duck_config()
    graph = cast(dict[str, object], config.setdefault("graph", {}))
    graph["backend"] = "postgres"  # load_config merges the file over defaults
    file_config: dict[str, object] = {"graph": {"backend": "postgres"}}
    errors = backend_key_errors(config, file_config, "duckdb")
    assert errors == [GRAPH_BACKEND_POSTGRES_ON_DUCKDB_ERROR]
    # The default-flip writes "duckdb" — an unchosen backend never trips.
    graph["backend"] = "duckdb"
    flipped: dict[str, object] = {"graph": {"backend": "duckdb"}}
    assert backend_key_errors(config, flipped, "duckdb") == []


def test_age_and_pgml_refusals_preserved() -> None:
    """The moved rules return the pre-move literals, in the fixed order."""
    config = _pgml_config("duckdb")
    # The age rule reads the merged config, like it did before the move.
    graph = cast(dict[str, object], config.setdefault("graph", {}))
    graph["backend"] = "age"
    errors = backend_key_errors(config, None, "duckdb")
    assert errors == [
        AGE_TEXT,
        PGML_EMBEDDER_TEXT,
        PGML_RERANKER_TEXT,
        PGML_EXTRACTION_TEXT,
    ]


def test_unknown_database_backend_not_a_mix() -> None:
    """An unknown engine value is the enum rule's job, never a mix."""
    config = _pgml_config("weird")
    file_config: dict[str, object] = {
        "graph": {"backend": "age", "duckdb_graph_backend": "duckpgq"},
        "retrieval": {"hnsw": {"ef_search": 400}},
    }
    assert backend_key_errors(config, file_config, "weird") == []


def test_wrapper_keeps_backward_signature() -> None:
    """backend_mix_errors(config) still answers with the always-on rules."""
    assert backend_mix_errors(get_default_config()) == []
    assert backend_mix_errors(_pgml_config("duckdb")) == [
        PGML_EMBEDDER_TEXT,
        PGML_RERANKER_TEXT,
        PGML_EXTRACTION_TEXT,
    ]
    # Explicit-set rules stay load-time-only: no file tree, no hnsw refusal.
    tuned = _duck_config()
    retrieval = cast(dict[str, object], tuned.setdefault("retrieval", {}))
    hnsw = cast(dict[str, object], retrieval.setdefault("hnsw", {}))
    hnsw["ef_search"] = 400
    assert backend_mix_errors(tuned) == []


def test_load_config_passes_file_tree_to_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_env_overrides: None
) -> None:
    """load_config feeds the raw file tree in, so hnsw refuses AT LOAD."""
    monkeypatch.chdir(tmp_path)
    raw: dict[str, object] = {
        "database": {"backend": "duckdb"},
        "retrieval": {"hnsw": {"ef_search": 400}},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config()
    assert HNSW_ON_DUCKDB_ERROR in str(excinfo.value)


def test_load_config_shipped_defaults_load_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_env_overrides: None
) -> None:
    """A write-back style file (defaults rendered) loads on both engines."""
    monkeypatch.chdir(tmp_path)
    raw: dict[str, object] = {
        "database": {"backend": "postgres"},
        "graph": {"duckdb_graph_backend": "cte"},
        "retrieval": {"hnsw": {"m": 16, "ef_construction": 128}},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert load_config()["database"]["backend"] == "postgres"


def test_packaged_default_graph_backend_follows_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_env_overrides: None
) -> None:
    """Issue #638: with no operator file, the packaged default follows duckdb.

    The plugin DuckDB study server runs with ``CORPUS_KB_DATABASE_BACKEND
    =duckdb`` and no config.yaml beside it. The packaged config renders
    ``graph.backend: age`` in-file, but a shipped default is not an
    operator choice: the load must follow duckdb, not trip the AGE gate.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORPUS_KB_DATABASE_BACKEND", "duckdb")
    assert not (tmp_path / "config.yaml").exists()
    config = load_config()
    assert config["database"]["backend"] == "duckdb"
    assert config["graph"]["backend"] == "duckdb"


def test_operator_file_graph_backend_age_still_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_env_overrides: None
) -> None:
    """Issue #638 keeps the operator-choice rule: an operator file that
    names ``graph.backend: age`` still trips the AGE gate under duckdb."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORPUS_KB_DATABASE_BACKEND", "duckdb")
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"graph": {"backend": "age"}}), encoding="utf-8"
    )
    with pytest.raises(ValueError) as excinfo:
        load_config()
    assert AGE_TEXT in str(excinfo.value)


class TestCloudConsentAndRestrictionGates:
    """Spec gate 5 convention: the cloud refusals are typed and tested.

    The consent refusal names ``coding.cloud.consent`` (config_error); the
    restriction refusal names the table (write_refused) — consent is
    necessary, never sufficient (C7, athena AM-04).
    """

    def test_cloud_consent_refusal_names_config_key(self) -> None:
        from corpus_kb.coding.cloud_client import (
            CLOUD_CONFIG_DEFAULTS,
            CloudConsentError,
            check_consent,
        )

        with pytest.raises(CloudConsentError, match=r"coding\.cloud\.consent"):
            check_consent(CLOUD_CONFIG_DEFAULTS)
        assert CLOUD_CONFIG_DEFAULTS["consent"] is False  # shipped off

    def test_cloud_restricted_refusal_names_the_table(self) -> None:
        from corpus_kb.coding.cloud_client import CloudRestrictedError, check_restricted

        with pytest.raises(CloudRestrictedError, match="interviews_raw"):
            check_restricted(restricted=True, table="interviews_raw")


# ---------------------------------------------------------------------------
# Google Slides ingest (#336): the unset service-account leaf refuses.
# ---------------------------------------------------------------------------


def test_google_slides_unset_service_account_refuses() -> None:
    """The default config carries no service account; ingest refuses loudly.

    The refusal is typed (ConfigError), names the exact config key, and
    carries the fix. It fires before any network or file work.
    """
    import asyncio

    from corpus_kb.errors import ConfigError
    from corpus_kb.web.google_slides import fetch_slides_pptx, slides_settings

    config = get_default_config()
    settings = slides_settings(config)
    assert settings.service_account_file is None
    with pytest.raises(ConfigError, match=r"ingestion\.google_slides\.service_account_file"):
        asyncio.run(
            fetch_slides_pptx(
                "https://docs.google.com/presentation/d/DECK123/edit",
                settings,
            )
        )


# ---------------------------------------------------------------------------
# SYNC-06 re-landed keys (#748): vector_index + qa_context_in_fts refuse
# under duckdb when the raw file sets them off the shipped defaults;
# storage.vector_type refuses any value the schema cannot serve.
# ---------------------------------------------------------------------------


def test_sync06_vector_index_off_refused_under_duckdb() -> None:
    """retrieval.vector_index: false is pgvector-only (no ANN index on duckdb)."""
    config = _duck_config()
    tuned: dict[str, object] = {"retrieval": {"vector_index": False}}
    assert VECTOR_INDEX_ON_DUCKDB_ERROR in backend_key_errors(config, tuned, "duckdb")
    assert backend_key_errors(config, {}, "duckdb") == []
    assert backend_key_errors(config, tuned, "postgres") == []


def test_sync06_qa_context_in_fts_refused_under_duckdb() -> None:
    """retrieval.qa_context_in_fts: true needs the Postgres tsvector arm."""
    config = _duck_config()
    tuned: dict[str, object] = {"retrieval": {"qa_context_in_fts": True}}
    assert QA_CONTEXT_FTS_ON_DUCKDB_ERROR in backend_key_errors(config, tuned, "duckdb")
    assert backend_key_errors(config, {}, "duckdb") == []
    assert backend_key_errors(config, tuned, "postgres") == []


def test_sync06_storage_vector_type_refused_when_not_schema_type() -> None:
    """storage.vector_type must name the schema-derived cast family."""
    for backend in ("duckdb", "postgres"):
        config = _backend_config(backend)
        tuned: dict[str, object] = {"storage": {"vector_type": "vector"}}
        assert VECTOR_TYPE_MISMATCH_ERROR in backend_key_errors(config, tuned, backend)
        shipped: dict[str, object] = {"storage": {"vector_type": "halfvec"}}
        assert backend_key_errors(config, shipped, backend) == []
        assert backend_key_errors(config, {}, backend) == []


def test_sync06_refusals_fire_at_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_env_overrides: None
) -> None:
    """load_config feeds the raw file tree in, so the new gates fire at load."""
    monkeypatch.chdir(tmp_path)
    raw: dict[str, object] = {
        "database": {"backend": "duckdb"},
        "retrieval": {"vector_index": False},
        "storage": {"vector_type": "vector"},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config()
    message = str(excinfo.value)
    assert VECTOR_INDEX_ON_DUCKDB_ERROR in message or VECTOR_TYPE_MISMATCH_ERROR in message
