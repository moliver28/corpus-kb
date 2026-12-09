"""Packaged-default ingest resources (issue #677; design from #638 finding 7).

The ingest pipeline reads two default resources: the ontology
(``config/ontology.yaml``) and the claim templates
(``config/claim_templates``). The config defaults are CWD-relative
strings, so an installed wheel (or the app image) outside a checkout
found no file and the run degraded. The resolution order is one ladder
for both:

1. An explicit config value (anything but the shipped default string).
2. The shipped default path under the working directory. A checkout or
   an operator copy puts ``config/`` there, so it stays the override.
3. The packaged copy inside the installed ``corpus_kb`` package.

The packaged copies are lockstep-guarded against the checkout-root
originals (``tests/test_packaging_assets.py``). The pattern follows the
packaged ``config.yaml`` (``config.py``) and the setup assets
(``_setup/setup_assets.py``). Only filesystem installs (wheel, pipx,
editable) are supported, exactly like those two precedents.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

DEFAULT_ONTOLOGY_PATH = "config/ontology.yaml"
DEFAULT_TEMPLATES_DIR = "config/claim_templates"
DEFAULT_SENTIMENT_LEXICON_PATH = "config/sentiment_lexicon.yaml"


def cwd_default(default: str) -> Path | None:
    """The shipped default path under the working directory, when present.

    That file is the operator override, so resolution keeps it ahead of
    the packaged copy. ``None`` means the packaged copy must step in.
    """
    candidate = Path(default)
    return candidate if candidate.exists() else None


def packaged_path(*parts: str) -> Path:
    """A real filesystem path to a packaged resource.

    Wheels and editable installs are filesystem layouts, so the
    traversable path is a real file path. Zip imports cannot serve a
    loadable path and stay unsupported (same contract as
    ``_setup.setup_assets``). A missing packaged resource raises when
    the caller reads it — a broken install must stay loud.
    """
    ref = resources.files("corpus_kb")
    for part in parts:
        ref = ref.joinpath(part)
    return Path(str(ref))


def resolve_ontology_path(config_value: object) -> Path:
    """The ontology ladder: explicit config path, cwd default, packaged copy.

    ``graph.ontology_path`` set to anything but the shipped default
    string names that exact file; a missing file stays a loud error.
    The shipped default resolves under the working directory when
    present, else to the packaged copy.
    """
    if isinstance(config_value, str) and config_value != DEFAULT_ONTOLOGY_PATH:
        return Path(config_value)
    override = cwd_default(DEFAULT_ONTOLOGY_PATH)
    if override is not None:
        return override
    return packaged_path("config", "ontology.yaml")


def resolve_templates_dir(config_value: object) -> Path:
    """The claim-template ladder: explicit config dir, cwd default, packaged.

    ``statements.templates_dir`` set to anything but the shipped default
    string names that exact directory; a missing directory stays a loud
    error. The shipped default resolves under the working directory when
    present, else to the packaged copy.
    """
    if isinstance(config_value, str) and config_value != DEFAULT_TEMPLATES_DIR:
        return Path(config_value)
    override = cwd_default(DEFAULT_TEMPLATES_DIR)
    if override is not None:
        return override
    return packaged_path("config", "claim_templates")


def resolve_sentiment_lexicon_path(config_value: object) -> Path | None:
    """The sentiment-lexicon ladder: explicit config path, cwd default, packaged.

    ``analysis.sentiment.lexicon_path`` set to anything but the shipped
    default string names that exact file; a missing file stays a loud
    error. ``None`` stays ``None`` (the screen tool then answers
    honestly that it has no lexicon). The shipped default resolves
    under the working directory when present, else to the packaged
    copy (issue #534 D1) — a wheel run outside a checkout keeps the
    lexicon instead of answering ``unavailable``.
    """
    if config_value is None:
        return None
    if isinstance(config_value, str) and config_value != DEFAULT_SENTIMENT_LEXICON_PATH:
        return Path(config_value)
    override = cwd_default(DEFAULT_SENTIMENT_LEXICON_PATH)
    if override is not None:
        return override
    return packaged_path("config", "sentiment_lexicon.yaml")


__all__ = [
    "DEFAULT_ONTOLOGY_PATH",
    "DEFAULT_SENTIMENT_LEXICON_PATH",
    "DEFAULT_TEMPLATES_DIR",
    "cwd_default",
    "packaged_path",
    "resolve_ontology_path",
    "resolve_sentiment_lexicon_path",
    "resolve_templates_dir",
]
