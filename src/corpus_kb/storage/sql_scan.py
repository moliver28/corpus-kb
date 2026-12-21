"""One lexical scanner for the DuckDB SQL shims.

The DuckDB driver rewrites and guards Postgres SQL text, so every shim must
agree on what counts as SQL. Two hand-rolled scanners used to disagree: one
tracked only quotes, the other stripped comments with regex passes. A ``/*``
inside a literal then opened a comment, and a ``--`` line holding an open
``/*`` swallowed the next statement.

:func:`scan_regions` classifies every character once, in one left-to-right
pass. The helpers below shape that classification for each caller, so the
cast rewriter, the append-only guard, and the ``corpus.``-qualification
guard share one seam.

Lexical rules:

- A ``--`` comment runs to the newline.
- A ``/* ... */`` block comment nests, as Postgres and DuckDB do.
- ``'...'`` and ``"..."`` end at the closing quote; a doubled quote is an
  escape inside the literal, never its end.
- ``E'...'`` and ``E"..."`` escape strings honor backslash escapes too.
- ``$$...$$`` and ``$tag$...$tag$`` bodies end at the matching tag.
- An unterminated region consumes the tail: the driver reports the parse
  error either way, and no guard may read past what it cannot parse.
"""

from __future__ import annotations

import re
from enum import IntEnum


class Region(IntEnum):
    """What one character of a statement is."""

    CODE = 0
    LITERAL = 1
    COMMENT = 2


#: ``$$`` or ``$tag$``. A bind placeholder (``$1``) never matches: a tag
#: starts with a letter or an underscore.
_DOLLAR_TAG_RE = re.compile(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$")

#: Identifier characters, so ``nameE'...'`` is not read as an escape string.
_IDENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")


def scan_regions(sql: str) -> list[Region]:
    """Classify every character of ``sql`` as CODE, LITERAL, or COMMENT."""
    regions = [Region.CODE] * len(sql)
    i = 0
    while i < len(sql):
        if sql.startswith("--", i):
            i = _fill(regions, Region.COMMENT, i, _line_end(sql, i))
        elif sql.startswith("/*", i):
            i = _fill(regions, Region.COMMENT, i, _block_end(sql, i))
        elif sql[i] in ("'", '"'):
            i = _fill(regions, Region.LITERAL, i, _quoted_end(sql, i))
        elif sql[i] == "$" and (tag := _dollar_tag(sql, i)) is not None:
            i = _fill(regions, Region.LITERAL, i, _dollar_end(sql, i, tag))
        else:
            i += 1
    return regions


def code_mask(sql: str) -> list[bool]:
    """Per-character keep-mask: True only where the character is SQL code."""
    return [region is Region.CODE for region in scan_regions(sql)]


def mask_comments(sql: str) -> str:
    """Blank comment characters with spaces; code and literals stay put."""
    return _mask(sql, Region.COMMENT)


def mask_non_code(sql: str) -> str:
    """Blank literal and comment characters with spaces; code stays put."""
    return _mask(sql, Region.LITERAL, Region.COMMENT)


def _mask(sql: str, *hidden: Region) -> str:
    """Replace each character in a hidden region with a space.

    Whitespace keeps its character, so line structure survives the mask and
    offsets stay stable for the caller's regex.
    """
    keep_out = frozenset(hidden)
    return "".join(
        " " if region in keep_out and not ch.isspace() else ch
        for ch, region in zip(sql, scan_regions(sql), strict=True)
    )


def _fill(regions: list[Region], kind: Region, start: int, stop: int) -> int:
    """Mark ``[start, stop)`` as ``kind`` and return ``stop``."""
    regions[start:stop] = [kind] * (stop - start)
    return stop


def _line_end(sql: str, start: int) -> int:
    """Index of the newline that ends the line comment, or the tail."""
    newline = sql.find("\n", start)
    return len(sql) if newline == -1 else newline


def _block_end(sql: str, start: int) -> int:
    """Index just past the block comment that starts at ``start``.

    Postgres nests block comments, so a close only counts when it balances
    the openers before it. An unterminated comment runs to the tail.
    """
    depth = 0
    i = start
    while i < len(sql):
        if sql.startswith("/*", i):
            depth += 1
            i += 2
        elif sql.startswith("*/", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return len(sql)


def _quoted_end(sql: str, start: int) -> int:
    """Index just past the quoted region that opens at ``start``."""
    quote = sql[start]
    escape = _is_escape_string(sql, start)
    i = start + 1
    while i < len(sql):
        if escape and sql[i] == "\\":
            i += 2  # the escaped character is data, the quote included
            continue
        if sql[i] == quote:
            if i + 1 < len(sql) and sql[i + 1] == quote:
                i += 2  # a doubled quote stays inside the literal
                continue
            return i + 1
        i += 1
    return len(sql)


def _is_escape_string(sql: str, quote_at: int) -> bool:
    """True when the quote opens an ``E'...'``-style escape string."""
    if quote_at == 0 or sql[quote_at - 1] not in "eE":
        return False
    return quote_at == 1 or sql[quote_at - 2] not in _IDENT_CHARS


def _dollar_tag(sql: str, start: int) -> str | None:
    """The opening tag when a dollar quote starts at ``start``, else None."""
    match = _DOLLAR_TAG_RE.match(sql, start)
    return match.group(0) if match else None


def _dollar_end(sql: str, start: int, tag: str) -> int:
    """Index just past the dollar-quoted body that opens at ``start``."""
    close = sql.find(tag, start + len(tag))
    return len(sql) if close == -1 else close + len(tag)
