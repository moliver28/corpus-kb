"""Bold-serif term spans from pypdf visitor fragments.

pypdf's ``visitor_text`` callback reports one text fragment at a time
with the font resource that drew it. A fragment is bold when its font
name marks a bold serif face: ``,Bold`` in the name and no ``Sans``.
Figure labels use sans-bold faces, so they stay out of the term spans.
:func:`bold_visitor` records the fragments; :func:`bold_spans`
reassembles them. Consecutive bold fragments join into one span; a
non-bold fragment ends the span. A span passes when its stripped text
is 3 to 61 letters and spaces (plus parentheses, slash, hyphen), does
not start with a structural label, and is new for its page by
casefold. Books with no bold faces yield no spans. Two known limits:
a term that flows across a page break splits into two spans, each
tested on its own, and the pattern matches ASCII letters only, so
accented terms fall back to the harvest paths.

Pure stdlib and deterministic: the spans come back in visitor order.
"""

from __future__ import annotations

import re
from collections.abc import Callable

#: A term-like bold span: letters, spaces, and a few separators only.
BOLD_TERM_RE = re.compile(r"^[A-Za-z][A-Za-z ()/-]{2,60}$")

#: Spans that name structure, never a concept.
BOLD_LABELS = ("figure", "table", "chapter", "section", "page", "appendix")


def basefont(font_resource: object) -> str:
    """The font resource's BaseFont name, or an empty string."""
    get = getattr(font_resource, "get", None)
    if not callable(get):
        return ""
    try:
        name = get("/BaseFont")
    except Exception:
        return ""
    return name if isinstance(name, str) else ""


def bold_visitor(fragments: list[tuple[bool, str]]) -> Callable[..., None]:
    """A pypdf visitor that records ``(is_bold, text)`` fragments in order."""

    def visit(text: object, cm: object, tm: object, font: object, size: object) -> None:
        del cm, tm, size
        if not isinstance(text, str):
            return
        name = basefont(font)
        fragments.append((",Bold" in name and "Sans" not in name, text))

    return visit


def bold_spans(fragments: list[tuple[bool, str]]) -> tuple[str, ...]:
    """Term-like bold spans from the fragments, in visitor order."""
    spans: list[str] = []
    buf = ""
    for bold, text in fragments:
        if bold:
            buf += text
            continue
        spans.append(buf)
        buf = ""
    spans.append(buf)
    terms: list[str] = []
    seen: set[str] = set()
    for span in spans:
        stripped = span.strip()
        if not BOLD_TERM_RE.fullmatch(stripped):
            continue
        key = stripped.casefold()
        if key in seen or key.startswith(BOLD_LABELS):
            continue
        seen.add(key)
        terms.append(stripped)
    return tuple(terms)
