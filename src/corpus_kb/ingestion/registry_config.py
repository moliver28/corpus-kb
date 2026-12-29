"""Strategy-name resolution helpers for the ingestion registry.

Kept separate from ``registry.py`` so the registry module stays under the
size ceiling while owning registration, lazy loading, and plugin discovery.
"""

from __future__ import annotations

from .base import DEFAULT_STRATEGY_NAME


def _profile_strategy_name(source_type: str, profile: object | None) -> str | None:
    """The strategy name the active profile maps for this source type."""
    raw = getattr(profile, "strategies", None)
    if not isinstance(raw, dict):
        return None
    value = raw.get(source_type)
    return value if isinstance(value, str) and value else None


def _ingestion_config(config: dict[str, object]) -> dict[str, object]:
    value = config.get("ingestion")
    return value if isinstance(value, dict) else {}


def _config_strategy_name(source_type: str, config: dict[str, object]) -> str | None:
    """The strategy name mapped for this document source_type, if any."""
    strategies = _ingestion_config(config).get("strategies")
    if not isinstance(strategies, dict):
        return None
    raw = strategies.get(source_type)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        from .registry import UnknownStrategyError

        raise UnknownStrategyError(
            f"ingestion.strategies[{source_type!r}] must name a strategy, got {raw!r}"
        )
    return raw


def _default_strategy_name(config: dict[str, object], profile: object | None = None) -> str:
    if profile is not None:
        raw = getattr(profile, "default_strategy", None)
        if isinstance(raw, str) and raw:
            return raw
    raw = _ingestion_config(config).get("default")
    return raw if isinstance(raw, str) and raw else DEFAULT_STRATEGY_NAME
