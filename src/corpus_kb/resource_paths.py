"""Packaged-default ingest resources (issue #638, finding 7).

The ingest pipeline reads two default resources: the ontology
(``config/ontology.yaml``) and the claim templates
(``config/claim_templates``). The config defaults are CWD-relative
strings, so an installed wheel outside a checkout found no file and the
run degraded. The resolution order is one ladder for both:

1. An explicit config value (anything but the shipped default string).
2. The shipped default path under the working directory. A checkout or
   an operator copy puts ``config/`` there, so it stays the override.
3. The packaged copy inside the installed ``corpus_kb`` package.

The packaged copies are lockstep-guarded against the checkout-root
originals (``tests/test_packaging_assets.py``). The pattern follows the
packaged ``config.yaml`` (``config.py``) and the analysis method
register mirror (``analysis/method_register_loader.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

DEFAULT_ONTOLOGY_PATH = "config/ontology.yaml"
DEFAULT_TEMPLATES_DIR = "config/claim_templates"


def cwd_default(default: str) -> Path | None:
    """The shipped default path under the working directory, when present.

    That file is the operator override, so resolution keeps it ahead of
    the packaged copy. ``None`` means the packaged copy must step in.
    """
    candidate = Path(default)
    return candidate if candidate.exists() else None


@contextmanager
def packaged_resource(*parts: str) -> Iterator[Path]:
    """A real filesystem path to a packaged resource, inside the block.

    The path is only valid inside the ``with`` block, so callers load or
    copy there. The shape matches the packaged ``config.yaml`` read in
    ``config.py``.
    """
    ref = resources.files("corpus_kb")
    for part in parts:
        ref = ref / part
    with resources.as_file(ref) as path:
        yield path
