"""Setup values shared by more than one setup leaf (issue #458).

The extension requirements and the shipped model list used to live in
``setup_steps``. Both ``setup_stack`` and the capability provisions read
them, so every reader imported ``setup_steps`` and closed an import
cycle. This module imports nothing from ``corpus_kb._setup``: any leaf
may read it without an edge to another leaf. ``setup_steps`` re-exports
the names, so the historical import surface holds.
"""

from __future__ import annotations

# PostgreSQL server extensions required by migrations 004/005.
EXTENSIONS: tuple[tuple[str, str], ...] = (
    ("age", "Apache AGE"),
    ("pgml", "PostgresML"),
)
EXTENSION_REMEDIATION = (
    "use the Corpus-KB docker-compose stack (corpus-kb setup) which bundles "
    "both extensions, or install manually: https://age.apache.org/ and "
    "https://github.com/postgresml/postgresml"
)

#: Per-extension probe answer: (present, version-or-detail).
ExtensionMap = dict[str, tuple[bool, str]]

# The shipped embedder (qwen3-embedding:4b fills the halfvec(2560) schema
# column; nomic-embed-text is 768d and every insert fails) plus the default chat model.
SETUP_REQUIRED_MODELS = ("qwen3-embedding:4b", "qwen3:4b")
