"""The operation catalogue: the statements family (Living Corpus W2).

Two read ops over the statement atoms: ``statements_list`` (newest-first
page, filterable by template and document) and ``statements_timeline``
(chronological history view, the belief-history leg). The claim-ops
triple (athena gate, agent-tasks/athena-claim-ops.md) adds three
read-only math ops: ``statements_saturation``, ``statements_merge``
(dry-run only), and ``statements_logic``. Registry-first rule: change
the row first, then the surfaces, then the gates. All strings are
plain English (ASD-STE100).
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

LIST_ENVELOPE = ("status", "statements", "count")
TIMELINE_ENVELOPE = ("status", "statements", "count")
SATURATION_ENVELOPE = (
    "status",
    "scopes",
    "clusters_top",
    "discovery_counts",
    "embedder",
    "tau_dup",
    "note",
)
MERGE_ENVELOPE = (
    "status",
    "groups",
    "subsumptions",
    "unresolved",
    "n_atoms",
    "n_groups",
    "n_absorbed",
    "reduction_ratio",
    "note",
)
LOGIC_ENVELOPE = ("status", "operator", "result", "note")

STATEMENTS_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="statements_list",
        family="statements",
        description=(
            "List statement atoms newest-first. Filters: template_id, document_id, limit."
        ),
        handler="corpus_kb.tools.statements_tools:statements_list",
        params=(
            _TENANT,
            ParamSpec("template_id"),
            ParamSpec("document_id"),
            # Issue #238: the page size lives here, not in the adapters.
            ParamSpec("limit", default=50),
        ),
        envelope_keys=LIST_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "statements_list"),
            SurfaceSpec(CLI, "statements-list"),
            SurfaceSpec(HTTP, "/api/statements/list", "POST"),
            SurfaceSpec(SOCKET, "statements_list"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="statements_timeline",
        family="statements",
        description=(
            "Chronological statement history for one text query — the "
            "belief-history view (valid_at first, supersede state shown)."
        ),
        handler="corpus_kb.tools.statements_tools:statements_timeline",
        params=(_TENANT, ParamSpec("text_query"), ParamSpec("limit", default=200)),
        envelope_keys=TIMELINE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "statements_timeline"),
            SurfaceSpec(CLI, "statements-timeline"),
            SurfaceSpec(HTTP, "/api/statements/timeline", "POST"),
            SurfaceSpec(SOCKET, "statements_timeline"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="statements_saturation",
        family="statements",
        description=(
            "Report claim-space saturation: Chao2 richness and incidence "
            "coverage over live statements. Read-only."
        ),
        handler="corpus_kb.tools.statements_tools:statements_saturation",
        params=(_TENANT, ParamSpec("project_id"), ParamSpec("template_id")),
        envelope_keys=SATURATION_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "statements_saturation"),
            SurfaceSpec(CLI, "statements-saturation"),
            SurfaceSpec(HTTP, "/api/statements/saturation", "POST"),
            SurfaceSpec(SOCKET, "statements_saturation"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="statements_merge",
        family="statements",
        description=(
            "Plan the minimal claim set behind four gates. Dry run only; "
            "write mode is refused until the blockers land."
        ),
        handler="corpus_kb.tools.statements_tools:statements_merge",
        params=(
            _TENANT,
            ParamSpec("project_id"),
            ParamSpec("template_id"),
            ParamSpec("write", default=False),
        ),
        envelope_keys=MERGE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "statements_merge"),
            SurfaceSpec(CLI, "statements-merge"),
            SurfaceSpec(HTTP, "/api/statements/merge", "POST"),
            SurfaceSpec(SOCKET, "statements_merge"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
    Operation(
        name="statements_logic",
        family="statements",
        description=(
            "Combine or derive claims: conjunction, disjunction, entailment, "
            "uplevel, negation, contradiction. Read-only envelopes."
        ),
        handler="corpus_kb.tools.statements_tools:statements_logic",
        params=(
            _TENANT,
            # Optional here, validated in the handler (conflicts_resolve precedent):
            # a missing operator answers the typed error naming the six.
            ParamSpec("operator"),
            ParamSpec("statement_a"),
            ParamSpec("statement_b"),
        ),
        envelope_keys=LOGIC_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "statements_logic"),
            SurfaceSpec(CLI, "statements-logic"),
            SurfaceSpec(HTTP, "/api/statements/logic", "POST"),
            SurfaceSpec(SOCKET, "statements_logic"),
        ),
        exit_codes=(0, 1, 2, 3),
    ),
)
