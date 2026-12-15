"""The operation catalogue: the content-identity retro pair (SYNC-04).

One op: ``dedup_retro`` — scan the tenant's documents, backfill missing
``document_content_sha`` rows from the stored chunks, and report duplicate
groups. Nothing is deleted. Registry-first rule: change the row first,
then the surfaces, then the gates. All strings are plain English
(ASD-STE100).
"""

from __future__ import annotations

from corpus_kb.contracts.model import (
    CLI,
    DEFAULT_TENANT_ID,
    HTTP,
    MCP,
    SOCKET,
    Operation,
    ParamSpec,
    SurfaceSpec,
)

_TENANT = ParamSpec("tenant_id", default=DEFAULT_TENANT_ID)

DEDUP_ENVELOPE = (
    "status",
    "scanned",
    "backfilled",
    "already_hashed",
    "skipped_no_text",
    "duplicate_groups",
    "duplicates",
)

DEDUP_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="dedup_retro",
        family="documents",
        description=(
            "Scan documents for missing content hashes, backfill them, "
            "and report duplicate groups. Nothing is deleted."
        ),
        handler="corpus_kb.tools.route_tools:dedup_retro",
        params=(ParamSpec("scope"), _TENANT),
        envelope_keys=DEDUP_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "dedup_retro"),
            SurfaceSpec(CLI, "dedup-retro"),
            SurfaceSpec(HTTP, "/api/documents/dedup-retro", "POST"),
            SurfaceSpec(SOCKET, "dedup_retro"),
        ),
        exit_codes=(0, 1, 3),
    ),
)
