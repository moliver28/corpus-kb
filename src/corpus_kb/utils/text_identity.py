"""Canonical Unicode text identity helpers.

Content hashes and near-duplicate tokens must not depend on whether a
caller supplied composed (NFC) or decomposed (NFD) text. Every identity
hash normalizes to NFC first, and the MinHash tokenizer does the same
before casefolding, so canonically equivalent text shares one identity.
"""

from __future__ import annotations

import hashlib
import unicodedata

__all__ = ["normalize_text", "normalized_sha256"]


def normalize_text(text: str) -> str:
    """Return ``text`` in Unicode NFC form (the canonical identity form)."""
    return unicodedata.normalize("NFC", text)


def normalized_sha256(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of the NFC-normalized text."""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()
