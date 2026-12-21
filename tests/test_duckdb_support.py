"""The ``corpus.``-qualification guard reads SQL code, not literal or comment text.

DuckDB names its catalog after the database file stem, so the DuckDB path
rejects ``corpus.``-qualified table references instead of rewriting them.
The guard scans the statement with the shared lexical scanner: a
``corpus.t`` that sits inside a string, a dollar-quoted body, or a comment
is data and never trips the check.
"""

from __future__ import annotations

import pytest

from corpus_kb.errors import ValidationError
from corpus_kb.storage.duckdb_support import _reject_corpus_qualified


def test_corpus_guard_rejects_a_real_qualified_reference() -> None:
    with pytest.raises(ValidationError):
        _reject_corpus_qualified("SELECT * FROM corpus.documents")


def test_corpus_guard_ignores_quoted_literals() -> None:
    _reject_corpus_qualified("SELECT 'corpus.t' AS name")
    _reject_corpus_qualified('SELECT "corpus.t" FROM documents')


def test_corpus_guard_ignores_dollar_quoted_bodies() -> None:
    """A ``$$`` or ``$tag$`` body is a literal, never a qualified name."""
    _reject_corpus_qualified("SELECT $$corpus.t$$ AS name")
    _reject_corpus_qualified("SELECT $body$a cross join corpus.t$body$ AS body")


def test_corpus_guard_ignores_comments() -> None:
    """A ``corpus.`` prefix inside a comment names no table."""
    _reject_corpus_qualified("/* corpus.documents */ SELECT 1")
    _reject_corpus_qualified("-- corpus.documents\nSELECT 1")
