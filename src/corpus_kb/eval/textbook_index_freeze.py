"""The frozen index reference artifact: entries, counts, JSON round-trip.

One normalized headword is one concept (Ruling 2); raw spellings merge
under one key but never disappear. The parsed reference freezes to JSON
with a format version and the book digest, so the recall denominator
stays reproducible after the PDF leaves the machine (AM-1106). The PDF
never enters the repository.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

__all__ = ["FORMAT_VERSION", "IndexEntry", "IndexReference"]

FORMAT_VERSION = "textbook-index-reference/2"


@dataclass(frozen=True)
class IndexEntry:
    """One concept from the index: its normalized key and provenance.

    ``raws`` keeps every original spelling that merged into this key.
    ``parent`` is the parent entry's key for sub-entries, else None.
    ``pages`` lists the printed page numbers; ``page_span`` counts the
    pages from first to last (0 when no pages printed).
    """

    key: str
    raws: tuple[str, ...]
    pages: tuple[int, ...]
    parent: str | None

    @property
    def page_span(self) -> int:
        """The page count from the first to the last printed page."""
        return (max(self.pages) - min(self.pages) + 1) if self.pages else 0


@dataclass(frozen=True)
class IndexReference:
    """The parsed index of one book, ready to freeze (AM-1106)."""

    format_version: str
    book_digest: str
    entries: tuple[IndexEntry, ...]
    crossref_count: int
    crossrefs: tuple[str, ...]
    hygiene: dict[str, int] = field(default_factory=dict)

    @property
    def collision_lines(self) -> int:
        """Index lines that merged into another entry's key."""
        return sum(len(set(entry.raws)) - 1 for entry in self.entries)

    def to_json(self) -> str:
        """The frozen JSON form; ``from_json`` reads it back exactly."""
        body = {
            "format_version": self.format_version,
            "book_digest": self.book_digest,
            "counts": {
                "entries": len(self.entries),
                "crossrefs": self.crossref_count,
                "collisions": self.collision_lines,
            },
            "hygiene": dict(sorted(self.hygiene.items())),
            "entries": [
                {
                    "key": entry.key,
                    "raws": list(entry.raws),
                    "pages": list(entry.pages),
                    "parent": entry.parent,
                }
                for entry in self.entries
            ],
            "crossrefs": list(self.crossrefs),
        }
        return json.dumps(body, indent=1, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> IndexReference:
        """Read a frozen reference; a foreign version is an honest error."""
        body = json.loads(text)
        if not isinstance(body, dict) or body.get("format_version") != FORMAT_VERSION:
            raise ValueError(f"index reference format is not {FORMAT_VERSION}")
        entries = tuple(
            IndexEntry(
                key=str(row["key"]),
                raws=tuple(str(raw) for raw in row["raws"]),
                pages=tuple(int(page) for page in row["pages"]),
                parent=None if row["parent"] is None else str(row["parent"]),
            )
            for row in body["entries"]
        )
        return cls(
            format_version=str(body["format_version"]),
            book_digest=str(body["book_digest"]),
            entries=entries,
            crossref_count=int(body.get("counts", {}).get("crossrefs", 0)),
            crossrefs=tuple(str(line) for line in body.get("crossrefs", [])),
            hygiene={str(k): int(v) for k, v in body.get("hygiene", {}).items()},
        )
