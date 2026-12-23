"""Lexical arm candidates for the R5 Postgres FTS study (issue #196).

The shipped research lexical arm ranks with
``plainto_tsquery('english', ...)`` against a default tsvector expression.
This module names the query-parser candidates the study compares; the
default arm stays the only one wired in production until a challenger
clears the statistical bar in ``research/lexical_study.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

from corpus_kb.errors import ValidationError

__all__ = [
    "BASELINE_ARM",
    "LEXICAL_ARMS",
    "LexicalArm",
    "resolve_lexical_arm",
    "tsquery_expression",
]


@dataclass(frozen=True)
class LexicalArm:
    """One candidate lexical query parser (Postgres tsquery function)."""

    name: str
    tsquery_function: str
    text_config: str = "english"
    note: str = ""

    def tsquery(self, param: str) -> str:
        """SQL tsquery expression over the bound query-text placeholder."""
        return f"{self.tsquery_function}('{self.text_config}', {param})"


LEXICAL_ARMS: dict[str, LexicalArm] = {
    "plainto": LexicalArm(
        name="plainto",
        tsquery_function="plainto_tsquery",
        note="Shipped arm: plain natural-language query, conjunctive lexemes.",
    ),
    "websearch": LexicalArm(
        name="websearch",
        tsquery_function="websearch_to_tsquery",
        note="Web-style parser: phrases, OR, and negation syntax.",
    ),
}

BASELINE_ARM = "plainto"


def resolve_lexical_arm(name: str) -> LexicalArm:
    """Return the named arm, or refuse an unknown name with the candidates."""
    arm = LEXICAL_ARMS.get(name)
    if arm is None:
        known = ", ".join(sorted(LEXICAL_ARMS))
        raise ValidationError(
            f"unknown lexical arm {name!r}.",
            remediation=f"Use one of the registered lexical arms: {known}.",
        )
    return arm


def tsquery_expression(name: str, param: str) -> str:
    """Render the named arm's tsquery call over a SQL placeholder."""
    return resolve_lexical_arm(name).tsquery(param)
