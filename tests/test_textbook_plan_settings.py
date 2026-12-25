"""The ``textbook.plan_enabled`` config key: reader, defaults, validation."""

from __future__ import annotations

from pathlib import Path

from corpus_kb._setup.validate_configs import (
    RUNTIME_CONFIG_KEYS,
    _textbook_block_errors,
    load_yaml,
    validate_runtime_config,
)
from corpus_kb.ingestion.strategies.textbook_settings import (
    DEFAULT_PLAN_ENABLED,
    TextbookSettings,
    settings_from,
)

ROOT = Path(__file__).resolve().parent.parent


def test_plan_enabled_defaults_false_and_reads_a_flag():
    assert settings_from({}).plan_enabled is False
    assert settings_from({"textbook": {"plan_enabled": True}}).plan_enabled is True
    assert settings_from({"textbook": {"plan_enabled": "yes"}}).plan_enabled is False


def test_default_constant_and_dataclass_default_are_false():
    assert DEFAULT_PLAN_ENABLED is False
    assert TextbookSettings().plan_enabled is False


def test_runtime_config_keys_declare_the_plan_flag():
    assert RUNTIME_CONFIG_KEYS["textbook.plan_enabled"] is bool


def test_shipped_yamls_default_the_plan_flag_to_false():
    for name in ("config.yaml", "src/corpus_kb/config.yaml"):
        block = load_yaml(ROOT / name)["textbook"]
        assert block["plan_enabled"] is False, name


def test_block_rules_accept_true_and_reject_a_string():
    block = {"min_pages": 120, "window_pages": 50}
    ok = _textbook_block_errors({**block, "plan_enabled": True})
    assert ok == []
    bad = _textbook_block_errors({**block, "plan_enabled": "yes"})
    assert any("textbook.plan_enabled: must be a bool" in error for error in bad)


def test_type_map_rejects_a_mistyped_plan_flag():
    config = load_yaml(ROOT / "src/corpus_kb/config.yaml")
    config["textbook"]["plan_enabled"] = "yes"
    errors = validate_runtime_config(config)
    assert any("key 'textbook.plan_enabled' must be bool" in error for error in errors)
