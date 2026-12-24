"""Ingestion strategy registry: registration, plugin discovery, resolution.

Resolution precedence (plan Section 0, pinned):
  1. EXPLICIT override (CLI --source-type / MCP tool param — a strategy name)
  2. the active profile's ``strategies[source_type]`` mapping
  3. project config mapping ``ingestion.strategies[source_type]``
  4. content detection (each registered strategy's detect() on the head) at
     confidence >= DETECT_ADOPT_CONFIDENCE
  5. the typed source_types registry (the spec's declared strategy)
  6. ``ingestion.default`` (a strategy name, default "default")

Built-ins register in code (see ``_ensure_ready``); third-party strategies load once via the
entry-point group; a broken plugin logs a warning, is skipped, never crashes ingest.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass

from corpus_kb.errors import ValidationError

from .base import DEFAULT_STRATEGY_NAME, DETECT_ADOPT_CONFIDENCE, DetectResult, IngestionStrategy
from .source_types import resolve_source_type

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "corpus_kb.ingestion_strategies"


class UnknownStrategyError(ValidationError):
    """A strategy name (explicit override or config mapping) is not registered; caller input."""


_REGISTRY: dict[str, IngestionStrategy] = {}
# Built-ins load on first use per strategy (importlib); construction imports none.
_BUILTINS: tuple[tuple[str, str, str], ...] = (
    ("default", "corpus_kb.ingestion.strategies.default", "DefaultStrategy"),
    ("pptx_structure", "corpus_kb.ingestion.strategies.pptx", "PptxStructureStrategy"),
    ("transcript", "corpus_kb.ingestion.strategies.transcript", "TranscriptStrategy"),
    ("web_structure", "corpus_kb.ingestion.strategies.web", "WebStructureStrategy"),
    ("code", "corpus_kb.ingestion.strategies.code", "CodeStrategy"),
    (
        "markdown_sections",
        "corpus_kb.ingestion.strategies.markdown_sections",
        "MarkdownSectionsStrategy",
    ),
    ("survey", "corpus_kb.ingestion.strategies.survey", "SurveyStrategy"),
    ("textbook", "corpus_kb.ingestion.strategies.textbook", "TextbookStrategy"),
)
_BUILTIN_NAMES = frozenset(name for name, _, _ in _BUILTINS)
_DEFERRED: dict[str, tuple[str, str]] = {}
_ready = False


def register_strategy(strategy: IngestionStrategy) -> None:
    """Register under ``name`` (idempotent overwrite); the ladder order stays fixed."""
    name = getattr(strategy, "name", None)
    if not isinstance(name, str) or not name:
        raise ValidationError("Ingestion strategy must expose a non-empty string 'name'")
    if not callable(getattr(strategy, "detect", None)) or not callable(
        getattr(strategy, "build_chunks", None)
    ):
        raise ValidationError(
            f"Ingestion strategy {name!r} must implement detect() and build_chunks()"
        )
    _DEFERRED.pop(name, None)
    _REGISTRY[name] = strategy


def strategy_names() -> list[str]:
    """All registered strategy names (built-ins + discovered plugins)."""
    _ensure_ready()
    names = [name for name, _, _ in _BUILTINS if name in _REGISTRY or name in _DEFERRED]
    names.extend(name for name in _REGISTRY if name not in _BUILTIN_NAMES)
    return names


def get_strategy(name: str) -> IngestionStrategy:
    """Look up a registered strategy; unknown names raise with the valid set."""
    _ensure_ready()
    if name not in _REGISTRY and name in _DEFERRED:
        module_name, class_name = _DEFERRED.pop(name)
        module = importlib.import_module(module_name)
        register_strategy(getattr(module, class_name)())
    if name not in _REGISTRY:
        valid = ", ".join(sorted(strategy_names()))
        raise UnknownStrategyError(
            f"Unknown ingestion strategy '{name}'. Valid strategies: {valid}"
        )
    return _REGISTRY[name]


def _ensure_ready() -> None:
    """Queue built-ins for per-strategy lazy import and discover plugins (once)."""
    global _ready
    if _ready:
        return
    _ready = True
    _DEFERRED.clear()
    for name, module_name, class_name in _BUILTINS:
        if name not in _REGISTRY:
            _DEFERRED[name] = (module_name, class_name)
    _discover_entry_points()


def _discover_entry_points() -> list[str]:
    """Load third-party strategies from the entry-point group (error-tolerant).

    Returns the registered names; a broken plugin logs a warning and is skipped.
    """
    loaded: list[str] = []
    try:
        from importlib.metadata import entry_points

        plugins = entry_points(group=ENTRY_POINT_GROUP)
    except Exception as exc:  # metadata scan itself failed
        logger.warning("Ingestion strategy entry-point scan failed: %s", exc)
        return loaded
    for plugin in plugins:
        try:
            factory = plugin.load()
            strategy = factory() if isinstance(factory, type) else factory
            register_strategy(strategy)
            loaded.append(str(getattr(strategy, "name", plugin.name)))
        except Exception as exc:
            logger.warning("Skipping broken ingestion-strategy plugin %r: %s", plugin.name, exc)
    return loaded


@dataclass(frozen=True)
class StrategyResolution:
    """The ONE strategy chosen for a document, with full provenance.

    ``detected`` names the strategy that won detection, whatever basis decided.
    """

    strategy: IngestionStrategy
    basis: str  # "explicit" | "profile" | "config" | "detection" | "registry" | "default"
    detection: DetectResult | None = None
    detected: str | None = None
    mapped_source_type: str | None = None


def resolve_strategy(
    source_type: str,
    filename: str,
    raw_head: str,
    config: dict[str, object],
    strategy_override: str | None = None,
    profile: object | None = None,
) -> StrategyResolution:
    """Resolve ONE strategy for one document (precedence pinned above).

    The profile's default beats the config's default. ``profile`` is a
    :class:`corpus_kb.profiles.IngestionProfile` (typed loosely so the registry
    never imports the profiles package). Unknown override or config-mapped
    names raise :class:`UnknownStrategyError` — loud, never a silent fallback.
    """
    _ensure_ready()
    detected_strategy, detection = _detect_best(source_type, filename, raw_head)
    detected_name = detected_strategy.name if detected_strategy is not None else None
    if strategy_override is not None:
        return StrategyResolution(
            get_strategy(strategy_override), "explicit", detection, detected_name
        )
    mapped_name = _profile_strategy_name(source_type, profile)
    if mapped_name is not None:
        return StrategyResolution(
            get_strategy(mapped_name), "profile", detection, detected_name, source_type
        )
    mapped_name = _config_strategy_name(source_type, config)
    if mapped_name is not None:
        return StrategyResolution(
            get_strategy(mapped_name), "config", detection, detected_name, source_type
        )
    if (
        detected_strategy is not None
        and detection is not None
        and detection.confidence >= DETECT_ADOPT_CONFIDENCE
    ):
        return StrategyResolution(detected_strategy, "detection", detection, detected_name)
    if (spec := resolve_source_type(source_type)) is not None:
        return StrategyResolution(
            get_strategy(spec.strategy), "registry", detection, detected_name, source_type
        )
    return StrategyResolution(
        get_strategy(_default_strategy_name(config, profile)), "default", detection, detected_name
    )


def _profile_strategy_name(source_type: str, profile: object | None) -> str | None:
    """The strategy name the active profile maps for this source type."""
    raw = getattr(profile, "strategies", None)
    if not isinstance(raw, dict):
        return None
    value = raw.get(source_type)
    return value if isinstance(value, str) and value else None


def _detect_best(
    source_type: str, filename: str, raw_head: str
) -> tuple[IngestionStrategy | None, DetectResult | None]:
    """Run every strategy's detect(); return the highest-confidence claim.

    A raising detect() is logged and skipped — detection is provenance, never a failure path.
    """
    best: tuple[float, IngestionStrategy, DetectResult] | None = None
    for name in strategy_names():
        strategy = get_strategy(name)
        try:
            result = strategy.detect(source_type, filename, raw_head)
        except Exception as exc:
            logger.warning("Strategy %s detect() failed: %s", name, exc)
            continue
        if best is None or result.confidence > best[0]:
            best = (result.confidence, strategy, result)
    return (best[1], best[2]) if best is not None else (None, None)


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
