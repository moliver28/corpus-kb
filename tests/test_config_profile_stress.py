"""Adversarial stress on the config/profile seams (Wave-3 Lane S, TEST-ONLY).

No services, no network. The boundary inputs: a malformed YAML config
file, a malformed YAML profile, a config file that is a YAML list, an
empty config file, unknown keys, and a missing overlay file. The contract
under stress (zero-drift rule 4: errors go through the taxonomy): a
malformed file raises a TYPED error from ``corpus_kb.errors``, never a raw
parser crash. Three tests here are strict xfails pinning the findings
recorded in this lane's report; the rest are green behavior pins.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from corpus_kb import config as config_module
from corpus_kb.errors import ConfigError, ValidationError
from corpus_kb.profiles.loader import load_profile


@pytest.fixture
def config_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch cwd with the config cache dropped around the test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CORPUS_KB_CONFIG", raising=False)
    monkeypatch.delenv("CORPUS_KB_CONFIG_OVERLAY", raising=False)
    config_module.invalidate_config_cache()
    yield tmp_path
    config_module.invalidate_config_cache()


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def _load(env: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    # Review #1: set the env var through monkeypatch, never os.environ — a
    # direct set leaks past the test's teardown and poisons later modules.
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(env / name))
    config_module.invalidate_config_cache()
    return config_module.load_config()


# ---------------------------------------------------------------------------
# FINDING 1 (strict xfail): malformed YAML config file -> raw ParserError
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    reason="FINDING 1 (Wave-3 Lane S): config.py:_load_yaml_mapping does not wrap "
    "yaml.YAMLError, so a malformed config file raises a raw "
    "yaml.parser.ParserError instead of the typed ConfigError.",
    strict=True,
)
def test_malformed_config_yaml_raises_typed_error(
    config_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(config_env / "bad.yaml", "database: {backend: duckdb\n  broken: [unclosed")
    with pytest.raises(ConfigError):
        _load(config_env, "bad.yaml", monkeypatch)


# ---------------------------------------------------------------------------
# FINDING 2 (strict xfail): malformed YAML profile -> raw ParserError
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    reason="FINDING 2 (Wave-3 Lane S): profiles/loader.py:load_profile calls "
    "yaml.safe_load unwrapped, so a malformed profile raises a raw "
    "yaml.parser.ParserError instead of the typed ValidationError.",
    strict=True,
)
def test_malformed_profile_yaml_raises_typed_error(config_env: Path) -> None:
    profiles = config_env / "profiles"
    profiles.mkdir()
    _write(profiles / "broken.yaml", "name: [unclosed\n  - bad\n")
    with pytest.raises(ValidationError):
        load_profile({"ingestion": {"profile": "broken"}, "profiles": {"dir": str(profiles)}})


# ---------------------------------------------------------------------------
# FINDING 3 (strict xfail): a YAML-list config file crashes untyped
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    reason="FINDING 3 (Wave-3 Lane S): a config file holding a YAML list passes "
    "the dict cast in config.py:_load_yaml_mapping and crashes in the merge "
    "with a raw AttributeError ('list' object has no attribute 'items') "
    "instead of the typed ConfigError.",
    strict=True,
)
def test_non_mapping_config_file_raises_typed_error(
    config_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(config_env / "list.yaml", "- a\n- b\n")
    with pytest.raises(ConfigError):
        _load(config_env, "list.yaml", monkeypatch)


# ---------------------------------------------------------------------------
# Green pins: the seams that already hold
# ---------------------------------------------------------------------------


def test_unknown_config_keys_are_ignored_and_defaults_preserved(
    config_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(
        config_env / "extra.yaml",
        "bogus_top_key: 42\nembedding:\n  dimensions: 768\n",
    )
    loaded = _load(config_env, "extra.yaml", monkeypatch)

    assert loaded["bogus_top_key"] == 42  # unknown keys ride along, never rejected
    assert loaded["embedding"]["dimensions"] == 768  # the explicit value wins
    defaults = config_module.get_default_config()
    for key in defaults:
        assert key in loaded, f"default block {key!r} lost to the unknown-key overlay"


def test_empty_config_file_yields_the_packaged_defaults(
    config_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(config_env / "empty.yaml", "")
    loaded = _load(config_env, "empty.yaml", monkeypatch)

    defaults = config_module.get_default_config()
    for key in defaults:
        assert key in loaded


def test_profile_unknown_keys_fail_loudly_and_typed(config_env: Path) -> None:
    profiles = config_env / "profiles"
    profiles.mkdir()
    _write(profiles / "unknown.yaml", "name: unknown\ndata_type: mixed\nbogus_top: 1\n")
    with pytest.raises(ValidationError, match="unknown keys"):
        load_profile({"ingestion": {"profile": "unknown"}, "profiles": {"dir": str(profiles)}})


def test_missing_overlay_file_raises_typed_error(config_env: Path, monkeypatch: Any) -> None:
    missing = config_env / "no-such-overlay.yaml"
    monkeypatch.setenv("CORPUS_KB_CONFIG_OVERLAY", str(missing))
    config_module.invalidate_config_cache()
    with pytest.raises(ConfigError, match="overlay file not found"):
        config_module.load_config()
