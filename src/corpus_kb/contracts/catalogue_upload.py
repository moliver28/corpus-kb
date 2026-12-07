"""The multipart upload operation row (owner ruling 4a, 2026-11-12).

One row: the browser upload front door. The route spools the form file and
calls the SAME ``ingest_file`` tool the file/CLI surfaces use, so the
receipt is the ``ingest_file`` envelope. Multipart form upload is an HTTP
shape by nature, so the wire shape of the HTTP surface stays
multipart-only (ruling 4a; the registry row ``ingest-upload`` mirrors
it). F3b (one runtime) adds the socket surface the same one-handler way:
the arm hands the named file to ``ingest_upload`` — the same handler —
so a routed caller beside the server gets the same receipt; CLI and MCP
surfaces stay undeclared (the browser owns those shapes).

All strings are plain English (ASD-STE100).
"""

from __future__ import annotations

from corpus_kb.contracts.catalogue import _TENANT
from corpus_kb.contracts.catalogue_ingest import _INGEST_EXTRA
from corpus_kb.contracts.envelopes import INGEST_ENVELOPE
from corpus_kb.contracts.model import HTTP, SOCKET, Operation, ParamSpec, SurfaceSpec

UPLOAD_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="ingest_upload",
        family="ingest",
        description=(
            "Upload one file by multipart form (field name file) and ingest "
            "it through the standard file pipeline."
        ),
        handler="corpus_kb.tools.ingest_upload_tools:ingest_upload",
        params=(ParamSpec("source_type"), _TENANT),
        envelope_keys=INGEST_ENVELOPE,
        http_extra=_INGEST_EXTRA,
        multipart=True,
        surfaces=(
            SurfaceSpec(HTTP, "/api/ingest/upload", "POST"),
            SurfaceSpec(SOCKET, "ingest_upload"),
        ),
    ),
)
