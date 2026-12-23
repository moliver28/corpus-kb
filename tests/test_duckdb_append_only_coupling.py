"""APPEND_ONLY_TABLES stays the exact twin of the pg append-only triggers.

DuckDB has no triggers, so the gateway refuses UPDATE/DELETE on the
append-only tables through the ``APPEND_ONLY_TABLES`` frozenset
(``storage/duckdb_support.py``). Postgres enforces the same rule with
BEFORE UPDATE/DELETE triggers inside the migrations. The two lists drift
independently unless something pins them together: this module parses
every non-rollback pg migration for trigger-guarded tables and requires
set equality with the frozenset.

The pattern mirrors ``test_queue_tools``' migration-text coupling pins.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from corpus_kb.storage.duckdb_support import APPEND_ONLY_TABLES, _check_append_only

REPO = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO / "src" / "corpus_kb" / "migrations"

_TRIGGER_EVENT_RE = re.compile(
    r"\bBEFORE\s+(UPDATE|DELETE)(?:\s+OR\s+(?:UPDATE|DELETE))?\s+ON\s+([A-Za-z_][A-Za-z_0-9]*)",
    re.IGNORECASE,
)


def _trigger_guarded_tables() -> set[str]:
    """Tables a numbered pg migration guards with BEFORE UPDATE/DELETE.

    Comment lines stay out: migration prose describes the rule in words
    that must not count as a trigger. Rollback files never create
    triggers, and the glob keeps them out anyway.
    """
    guarded: set[str] = set()
    for path in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
        body = "\n".join(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("--")
        )
        for match in _TRIGGER_EVENT_RE.finditer(body):
            guarded.add(match.group(2).lower())
    return guarded


def test_append_only_frozenset_matches_the_pg_triggers() -> None:
    """The DuckDB guard set equals the pg trigger-guarded table set, exactly."""
    guarded = _trigger_guarded_tables()
    assert guarded, "the trigger parse found nothing; the pattern is broken"
    assert set(APPEND_ONLY_TABLES) == guarded, (
        f"APPEND_ONLY_TABLES drift: duckdb-only={sorted(set(APPEND_ONLY_TABLES) - guarded)}, "
        f"pg-trigger-only={sorted(guarded - set(APPEND_ONLY_TABLES))}"
    )


def test_append_only_guard_sees_through_a_block_comment() -> None:
    """The guard is the only append-only enforcement on DuckDB.

    The DuckDB mirror drops the pg triggers, so a statement that hides an
    UPDATE or DELETE behind a block comment must still be refused.
    """
    from corpus_kb.errors import ConflictError

    for sql in (
        "/* note */ UPDATE chunk_signals SET score = 1",
        "/* a\n b */\nDELETE FROM chunk_codes",
    ):
        with pytest.raises(ConflictError):
            _check_append_only(sql)


def test_append_only_guard_sees_through_a_line_comment_holding_an_open_block() -> None:
    """A ``--`` comment that holds an unclosed ``/*`` ends at its newline.

    The line comment does not reach past the newline, so the UPDATE on the
    next line is real SQL. A regex pass that strips ``/* ... */`` first
    deletes that UPDATE with the comment tail and the guard misses it.
    """
    from corpus_kb.errors import ConflictError

    sql = "-- a /* b\nUPDATE chunk_signals SET score = 1\n*/"
    with pytest.raises(ConflictError):
        _check_append_only(sql)


def test_append_only_guard_sees_through_a_nested_block_comment() -> None:
    """Postgres nests block comments, so the inner close ends nothing.

    A flat ``/* ... */`` strip ends the comment at the inner close and
    leaves a stray ``*/`` in front of the UPDATE, so the anchored verb
    match never fires.
    """
    from corpus_kb.errors import ConflictError

    sql = "/* outer /* inner */ */ UPDATE chunk_signals SET score = 1"
    with pytest.raises(ConflictError):
        _check_append_only(sql)


def test_append_only_guard_ignores_writes_that_only_appear_in_a_comment() -> None:
    """Comment text is not SQL: no write runs, so the guard stays quiet."""
    for sql in (
        "-- UPDATE chunk_signals SET score = 1",
        "/* DELETE FROM chunk_codes */ SELECT 1",
        "SELECT '/*' AS opener",
        "SELECT 'UPDATE chunk_signals SET score = 1' AS note",
    ):
        _check_append_only(sql)


def test_append_only_guard_still_refuses_a_write_beside_a_literal() -> None:
    """A string literal in the statement body never hides the real verb."""
    from corpus_kb.errors import ConflictError

    with pytest.raises(ConflictError):
        _check_append_only("UPDATE chunk_signals SET note = '/* */'")
