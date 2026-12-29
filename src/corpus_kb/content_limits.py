"""Bounds on archive expansion and chunk fan-out (RED-A-03).

The upload route caps compressed bytes. A ZIP-based office file (DOCX,
PPTX) can still expand far past that cap before a parser finishes. This
module checks the archive with bounded entry reads BEFORE the parser builds
XML strings, and caps element size, element count, and chunk count.

Caps:

- ``MAX_DECOMPRESSED_BYTES``: fixed decompressed ceiling (16 MiB).
- ``decompressed_cap_for_config``: the smaller of the fixed ceiling and the
  configured ``ui.spa.max_upload_mb`` upload cap.
- ``MAX_ZIP_ENTRIES``: archive member count.
- ``MAX_ZIP_ENTRY_BYTES``: one archive member's decompressed size.
- ``MAX_ELEMENT_CHARS``: one parsed element's text length.
- ``MAX_ELEMENTS_PER_DOCUMENT`` / ``MAX_CHUNKS_PER_DOCUMENT``: fan-out.
"""

from __future__ import annotations

import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from corpus_kb.config_defaults_features import SPA_MAX_UPLOAD_MB_DEFAULT
from corpus_kb.errors import OversizedContentError

BYTES_PER_MB = 1024 * 1024
ZIP_READ_CHUNK_BYTES = 64 * 1024
MAX_ZIP_ENTRIES = 4096
MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 16 * 1024 * 1024
MAX_ELEMENT_CHARS = 1_000_000
MAX_ELEMENTS_PER_DOCUMENT = 50_000
MAX_CHUNKS_PER_DOCUMENT = 20_000

_ZIPPED_OFFICE_SUFFIXES = frozenset(
    {".docx", ".docm", ".pptx", ".pptm", ".xlsx", ".xlsm", ".odt", ".epub"}
)


def _upload_cap_mb(config: Mapping[str, object] | None) -> int:
    ui = (config or {}).get("ui")
    spa = ui.get("spa") if isinstance(ui, dict) else None
    raw = spa.get("max_upload_mb") if isinstance(spa, dict) else None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return SPA_MAX_UPLOAD_MB_DEFAULT
    return raw


def decompressed_cap_for_config(config: Mapping[str, object] | None) -> int:
    """The decompressed-size cap: the smaller of the fixed ceiling and upload cap."""
    return min(MAX_DECOMPRESSED_BYTES, _upload_cap_mb(config) * BYTES_PER_MB)


def is_zipped_office_path(path: Path) -> bool:
    """True when the path names a ZIP-based office format."""
    return path.suffix.lower() in _ZIPPED_OFFICE_SUFFIXES


def enforce_zip_limits(path: Path, *, max_total_bytes: int | None = None) -> None:
    """Bound decompressed ZIP bytes with bounded reads before parsing.

    A malformed archive returns quietly: the parser owns its own error.
    The declared central-directory sizes give a fast refusal; the actual
    streaming read enforces the cap even when a member header lies.
    """
    cap = MAX_DECOMPRESSED_BYTES if max_total_bytes is None else max_total_bytes
    try:
        if not is_zipped_office_path(path) and not zipfile.is_zipfile(path):
            return
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        return
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise OversizedContentError(
                f"{path.name} has {len(infos)} archive entries. The limit is {MAX_ZIP_ENTRIES}."
            )
        declared = sum(max(info.file_size, 0) for info in infos)
        if declared > cap:
            raise _too_large(path, cap)
        total = 0
        for info in infos:
            if info.is_dir():
                continue
            entry_total = 0
            with archive.open(info) as entry:
                while True:
                    chunk = entry.read(ZIP_READ_CHUNK_BYTES)
                    if not chunk:
                        break
                    entry_total += len(chunk)
                    total += len(chunk)
                    if entry_total > MAX_ZIP_ENTRY_BYTES or total > cap:
                        raise _too_large(path, cap)


def enforce_element_limits(elements: Sequence[object]) -> None:
    """Cap parsed element count and each element's text length."""
    if len(elements) > MAX_ELEMENTS_PER_DOCUMENT:
        raise OversizedContentError(
            f"The document has {len(elements)} elements. The limit is {MAX_ELEMENTS_PER_DOCUMENT}."
        )
    for index, element in enumerate(elements):
        text = getattr(element, "text", None)
        if isinstance(text, str) and len(text) > MAX_ELEMENT_CHARS:
            raise OversizedContentError(
                f"Element {index} has {len(text)} characters. The limit is {MAX_ELEMENT_CHARS}."
            )


def _too_large(path: Path, cap: int) -> OversizedContentError:
    return OversizedContentError(
        f"{path.name} expands past the {cap} byte decompressed-size limit."
    )


__all__ = [
    "BYTES_PER_MB",
    "MAX_CHUNKS_PER_DOCUMENT",
    "MAX_DECOMPRESSED_BYTES",
    "MAX_ELEMENTS_PER_DOCUMENT",
    "MAX_ELEMENT_CHARS",
    "MAX_ZIP_ENTRIES",
    "MAX_ZIP_ENTRY_BYTES",
    "ZIP_READ_CHUNK_BYTES",
    "decompressed_cap_for_config",
    "enforce_element_limits",
    "enforce_zip_limits",
    "is_zipped_office_path",
]
