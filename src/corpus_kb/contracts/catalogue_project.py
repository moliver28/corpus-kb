"""The operation catalogue: the project-table family (Track C).

Three ops over the per-project raw tables: ``project_provision`` (create
``raw_<slug>`` + its registry row), ``project_list`` (the registry rows
with live row counts), ``project_drop`` (drop the table and its row).
The W4 claim pair joins documents to projects through ``project_claims``;
``project_merge`` (SYNC-07) folds one study's claims into another
project on demand. The physical tables are the ONE sanctioned dynamic-DDL
seam (``storage/project_tables.py``); the registry migration enumerates
them so every gate sees them. Registry-first rule: change the row first,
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

PROVISION_ENVELOPE = ("status", "table", "registry_id", "backend", "already_provisioned")
LIST_ENVELOPE = ("status", "entries", "count")
DROP_ENVELOPE = ("status", "table", "dropped_rows")
CLAIM_ENVELOPE = ("status", "doc_id", "project_id", "source_project_id", "claimed")
CLAIM_LIST_ENVELOPE = ("status", "entries", "count")
ROUTE_ENVELOPE = ("status", "active_project_id", "active_project_slug", "changed")
REFERENCE_ENVELOPE = ("status", "entries", "count")
MERGE_ENVELOPE = (
    "status",
    "source_project_id",
    "target_project_id",
    "merged",
    "skipped_duplicates",
    "already_claimed",
    "entries",
)

PROJECT_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="project_provision",
        family="project",
        description=(
            "Create the raw table for one project slug. Idempotent: a "
            "repeat provision answers the existing registry row."
        ),
        handler="corpus_kb.tools.project_tools:project_provision",
        params=(
            ParamSpec("slug", required=True),
            ParamSpec("project_id"),
            _TENANT,
        ),
        envelope_keys=PROVISION_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_provision"),
            SurfaceSpec(CLI, "project-provision"),
            SurfaceSpec(HTTP, "/api/project/provision", "POST"),
            SurfaceSpec(SOCKET, "project_provision"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="project_list",
        family="project",
        description=(
            "List the provisioned project raw tables with a live row "
            "count for each. A missing table answers row_count null."
        ),
        handler="corpus_kb.tools.project_tools:project_list",
        params=(_TENANT,),
        envelope_keys=LIST_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_list"),
            SurfaceSpec(CLI, "project-list"),
            SurfaceSpec(HTTP, "/api/project/list", "POST"),
            SurfaceSpec(SOCKET, "project_list"),
        ),
        exit_codes=(0, 1, 3),
    ),
    Operation(
        name="project_drop",
        family="project",
        description=(
            "Drop one project raw table and its registry row in one "
            "transaction. The envelope states how many rows were lost."
        ),
        handler="corpus_kb.tools.project_tools:project_drop",
        params=(
            ParamSpec("slug", required=True),
            _TENANT,
        ),
        envelope_keys=DROP_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_drop"),
            SurfaceSpec(CLI, "project-drop"),
            SurfaceSpec(HTTP, "/api/project/drop", "POST"),
            SurfaceSpec(SOCKET, "project_drop"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="project_claim",
        family="project",
        description=(
            "Claim one stored document into the named project. The origin "
            "document stays; the claim row joins it to the project."
        ),
        handler="corpus_kb.tools.project_tools:project_claim",
        params=(
            ParamSpec("doc_id", required=True),
            ParamSpec("slug", required=True),
            ParamSpec("project_id"),
            _TENANT,
        ),
        envelope_keys=CLAIM_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_claim"),
            SurfaceSpec(CLI, "project-claim"),
            SurfaceSpec(HTTP, "/api/project/claim", "POST"),
            SurfaceSpec(SOCKET, "project_claim"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="project_claim_list",
        family="project",
        description=(
            "List the project claims, filtered by doc or project slug. "
            "Entries order by project and document id."
        ),
        handler="corpus_kb.tools.project_tools:project_claim_list",
        params=(
            ParamSpec("doc_id"),
            ParamSpec("slug"),
            _TENANT,
        ),
        envelope_keys=CLAIM_LIST_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_claim_list"),
            SurfaceSpec(CLI, "project-claim-list"),
            SurfaceSpec(HTTP, "/api/project/claim-list", "POST"),
            SurfaceSpec(SOCKET, "project_claim_list"),
        ),
        exit_codes=(0, 1, 3),
    ),
    Operation(
        name="project_merge",
        family="project",
        description=(
            "Merge one source study into a target project. Claims each "
            "source document into the target; skips documents whose "
            "content hash is already in the target. On demand only."
        ),
        handler="corpus_kb.tools.merge_tools:project_merge",
        params=(
            ParamSpec("source_slug", required=True),
            ParamSpec("target_slug", required=True),
            _TENANT,
        ),
        envelope_keys=MERGE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_merge"),
            SurfaceSpec(CLI, "project-merge"),
            SurfaceSpec(HTTP, "/api/project/merge", "POST"),
            SurfaceSpec(SOCKET, "project_merge"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="project_route",
        family="project",
        description=(
            "Get or set the tenant's active project. With a slug the op "
            "binds it; without one the op reports the current binding; "
            "an empty string unbinds."
        ),
        handler="corpus_kb.tools.route_tools:project_route",
        params=(ParamSpec("slug"), _TENANT),
        envelope_keys=ROUTE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_route"),
            SurfaceSpec(CLI, "project-route"),
            SurfaceSpec(HTTP, "/api/project/route", "POST"),
            SurfaceSpec(SOCKET, "project_route"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="project_reference",
        family="project",
        description=(
            "List the documents one project references through its "
            "claims, with each document's source metadata. Read-only."
        ),
        handler="corpus_kb.tools.route_tools:project_reference",
        params=(ParamSpec("slug", required=True), _TENANT),
        envelope_keys=REFERENCE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "project_reference"),
            SurfaceSpec(CLI, "project-reference"),
            SurfaceSpec(HTTP, "/api/project/reference", "POST"),
            SurfaceSpec(SOCKET, "project_reference"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
)
