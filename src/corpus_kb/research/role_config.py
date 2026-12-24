"""Typed reader for the ``research.*`` role-engine config keys (issue #792).

The config-backend parity gate checks that this file mentions each key it
reads: ``research.org_domains``, ``research.known_moderators``,
``research.known_observers``, ``research.consumer_domains`` and
``research.fuzzy_threshold`` (the alias ``research.role_fuzzy_threshold``
is accepted too).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_FUZZY_THRESHOLD = 82
DEFAULT_CONSUMER_DOMAINS = (
    "gmail.com",
    "outlook.com",
    "hotmail.com",
    "yahoo.com",
    "icloud.com",
    "me.com",
    "live.com",
    "msn.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
)
ROLE_CONFIG_DEFAULTS: dict[str, object] = {
    "org_domains": [],
    "known_moderators": [],
    "known_observers": [],
    "consumer_domains": list(DEFAULT_CONSUMER_DOMAINS),
    "fuzzy_threshold": DEFAULT_FUZZY_THRESHOLD,
}

_RESEARCH_KEYS = {
    "org_domains",
    "known_moderators",
    "known_observers",
    "consumer_domains",
    "fuzzy_threshold",
    "role_fuzzy_threshold",
}


@dataclass(frozen=True)
class RoleConfig:
    """Resolved role-engine settings: domains, allowlists, fuzzy threshold."""

    org_domains: frozenset[str]
    known_moderators: tuple[str, ...]
    known_observers: tuple[str, ...]
    consumer_domains: frozenset[str]
    fuzzy_threshold: float

    @classmethod
    def from_config(cls, config: Mapping[str, object] | None) -> RoleConfig:
        """Build settings from a full config or a bare ``research`` block."""
        block: Mapping[str, object] = {}
        if config:
            research = config.get("research")
            if isinstance(research, Mapping):
                block = research
            elif any(key in config for key in _RESEARCH_KEYS):
                block = config
        raw_consumer = block.get("consumer_domains")
        consumer = _domain_set(
            raw_consumer if raw_consumer is not None else DEFAULT_CONSUMER_DOMAINS
        )
        raw_threshold = block.get(
            "fuzzy_threshold", block.get("role_fuzzy_threshold", DEFAULT_FUZZY_THRESHOLD)
        )
        threshold = _threshold(raw_threshold)
        return cls(
            org_domains=_domain_set(block.get("org_domains", ())),
            known_moderators=_entries(block.get("known_moderators", ())),
            known_observers=_entries(block.get("known_observers", ())),
            consumer_domains=consumer,
            fuzzy_threshold=threshold,
        )


def _threshold(raw: object) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return float(DEFAULT_FUZZY_THRESHOLD)


def _domain_set(values: object) -> frozenset[str]:
    if not isinstance(values, (list, tuple, set)):
        return frozenset()
    return frozenset(
        str(value).strip().lower().lstrip("@") for value in values if str(value).strip()
    )


def _entries(values: object) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple, set)):
        return ()
    return tuple(str(value).strip() for value in values if str(value).strip())
