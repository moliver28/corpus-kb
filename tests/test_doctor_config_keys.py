"""Doctor config-keys check tests (PR-9 residue scope).

``config_key_check`` mirrors the env check's config-rot notion for the
user's config files: an unknown leaf key is WARN, the defaults-only file
and a missing user file are OK, and overlays are scanned too.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

from corpus_kb._setup import doctor_config_keys
from corpus_kb.config import get_default_config


def _patch_paths(monkeypatch, user_config, overlays=()):
    monkeypatch.setattr(doctor_config_keys, "config_file_path", lambda: user_config)
    monkeypatch.setattr(doctor_config_keys, "config_overlay_paths", lambda: list(overlays))


def test_ok_when_no_user_config(monkeypatch):
    _patch_paths(monkeypatch, None)
    check = doctor_config_keys.config_key_check()
    assert check.status == "ok"


def test_ok_on_defaults_only_config(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(get_default_config()), encoding="utf-8")
    _patch_paths(monkeypatch, path)
    check = doctor_config_keys.config_key_check()
    assert check.status == "ok"


def test_warn_on_unknown_key(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    config = get_default_config()
    config["retrieval"]["typo_knob"] = 3
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    _patch_paths(monkeypatch, path)
    check = doctor_config_keys.config_key_check()
    assert check.status == "warn"
    assert "retrieval.typo_knob" in check.detail
    assert check.fix


def test_legacy_alias_key_not_warned(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"search": {"hnsw": {"ef_search": 200}}}), encoding="utf-8")
    _patch_paths(monkeypatch, path)
    check = doctor_config_keys.config_key_check()
    assert check.status == "ok"


def test_overlay_scanned_and_warned(tmp_path, monkeypatch):
    overlay = tmp_path / "study.yaml"
    overlay.write_text(yaml.safe_dump({"server": {"nope": 1}}), encoding="utf-8")
    _patch_paths(monkeypatch, None, overlays=[overlay])
    check = doctor_config_keys.config_key_check()
    assert check.status == "warn"
    assert "server.nope" in check.detail


# ---------------------------------------------------------------------------
# postgres_extra_check (perf program W1-b: the [postgres] extra)
# ---------------------------------------------------------------------------


def _spec_found(monkeypatch: pytest.MonkeyPatch, present: bool) -> None:

    def fake_find_spec(name: str, *args: object, **kwargs: object) -> object:
        if name == "asyncpg":
            return object() if present else None
        return importlib.util.find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)


def test_postgres_extra_ok_when_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    _spec_found(monkeypatch, present=True)
    check = doctor_config_keys.postgres_extra_check({})
    assert check.status == "ok"
    assert "asyncpg installed" in check.detail


def test_postgres_extra_ok_on_duckdb_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _spec_found(monkeypatch, present=False)
    check = doctor_config_keys.postgres_extra_check({"database": {"backend": "duckdb"}})
    assert check.status == "ok"
    assert "not needed" in check.detail


def test_postgres_extra_warns_when_backend_needs_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _spec_found(monkeypatch, present=False)
    check = doctor_config_keys.postgres_extra_check(
        {"database": {"backend": "postgres", "connection_string": "postgresql://x/y"}}
    )
    assert check.status == "warn"
    assert "asyncpg is missing" in check.detail
    assert "pip install" in check.fix


def test_file_warnings_returns_empty_for_a_non_mapping_yaml(tmp_path):
    doc = tmp_path / "overlay.yaml"
    doc.write_text("- just\n- a\n- list\n", encoding="utf-8")
    assert doctor_config_keys._file_warnings(doc, "test") == []


def _gate_config(backend: str) -> dict:
    config = get_default_config()
    config["database"]["backend"] = backend
    return config


def test_gate_ok_on_defaults(monkeypatch):
    file_config = get_default_config()
    check = doctor_config_keys.config_gate_check(file_config, file_config, "duckdb")
    assert check.status == "ok"


def test_gate_fails_and_names_backend(tmp_path, monkeypatch):
    file_config = get_default_config()
    file_config["retrieval"]["vector_index"] = False
    config = _gate_config("duckdb")
    check = doctor_config_keys.config_gate_check(config, file_config, "duckdb")
    assert check.status == "fail"
    assert "retrieval.vector_index" in check.detail


def test_gate_uses_explicit_backend_argument(tmp_path, monkeypatch):
    file_config = get_default_config()
    file_config["retrieval"]["vector_index"] = False
    check = doctor_config_keys.config_gate_check(_gate_config("postgres"), file_config, "duckdb")
    assert check.status == "fail"


def test_gate_silent_when_postgres_backend(tmp_path, monkeypatch):
    file_config = get_default_config()
    file_config["retrieval"]["vector_index"] = False
    check = doctor_config_keys.config_gate_check(_gate_config("postgres"), file_config, "postgres")
    assert check.status == "ok"
