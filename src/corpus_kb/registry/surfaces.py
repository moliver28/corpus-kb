"""The research/coding surface register — the ONE source of truth (seam R1).

One row per surface: CLI path, MCP tool, HTTP route, one-line description.
The harness pack is GENERATED from the WRAPPERS re-exported here (a hand
edit fails ``--check``). STRICTLY STDLIB-ONLY (r9): loaders read this file
by path, not as a package member.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path as _Path
from typing import NamedTuple

# -- Surfaces: one row per research/coding command pair (CLI + MCP) -------


class Surface(NamedTuple):
    """One research/coding surface (CLI subcommand + MCP tool).

    NamedTuple (not dataclass): path loaders work without ``sys.modules``
    registration, which dataclass annotation resolution would need.
    """

    name: str
    cli_path: str
    mcp_tool: str
    description: str
    http_route: str | None = None  # set for every surface outside the parity allowlist
    # Transports declared; default full parity (ruling 4a exempts upload).
    surfaces: tuple[str, ...] = ("cli", "mcp", "http")


SURFACES: tuple[Surface, ...] = (
    Surface(
        name="research-ingest-transcript",
        cli_path="research ingest-transcript",
        mcp_tool="research_ingest_transcript",
        description="Ingest ONE transcript (txt/vtt/srt/csv/docx): turns, roles, exchanges.",
        http_route="/api/research/ingest-transcript",
    ),
    Surface(
        name="research-ingest",
        cli_path="research ingest",
        mcp_tool="research_ingest",
        description="Dynamic ingest of file/dir/glob with dedup; --watch tails a drop dir.",
        http_route="/api/research/ingest",
    ),
    Surface(
        name="coding-run",
        cli_path="coding run",
        mcp_tool="coding_run",
        description=("Deductive run: score text against a fixed codebook; calibrated thresholds."),
        http_route="/api/coding/run",
    ),
    Surface(
        name="coding-inductive",
        cli_path="coding inductive",
        mcp_tool="inductive_run",
        description="Inductive pass: summaries, theme clusters, proposed codes.",
        http_route="/api/coding/inductive",
    ),
    Surface(
        name="codebook-promote",
        cli_path="codebook promote",
        mcp_tool="codebook_promote",
        description="Promote a proposed code into a NEW codebook version (human gate).",
        http_route="/api/codebook/promote",
    ),
    Surface(
        name="research-report",
        cli_path="research report",
        mcp_tool="research_report",
        description="Governance report: coverage, coding overlap, agreement between coders, gates.",
        http_route="/api/research/report",
    ),
    Surface(
        name="review-accept",
        cli_path="review accept",
        mcp_tool="review_execute",
        description="Confirm the model's assignment for one CodingAssignment (human review).",
        http_route="/api/review/execute",
    ),
    Surface(
        name="review-override",
        cli_path="review override",
        mcp_tool="review_execute",
        description="Overrule the model's assignment for one CodingAssignment.",
        http_route="/api/review/execute",
    ),
    Surface(
        name="notebook-ask",
        cli_path="research ask",
        mcp_tool="notebook_ask",
        description="Grounded Q&A: cited sentences; retrieval-only mode = zero LLM calls.",
        http_route="/api/notebook/ask",
    ),
    Surface(
        name="notebook-evidence",
        cli_path="research evidence",
        mcp_tool="notebook_evidence",
        description="Evidence for one code: ranked units with flags + conformal sizes.",
        http_route="/api/notebook/evidence",
    ),
    Surface(
        name="notebook-uncoded",
        cli_path="research uncoded",
        mcp_tool="notebook_uncoded",
        description="Uncoded units ranked by nearest-code margin (the no-missing-clusters radar).",
        http_route="/api/notebook/uncoded",
    ),
    Surface(
        name="notebook-overlap",
        cli_path="research overlap",
        mcp_tool="notebook_overlap",
        description="Code overlap: flagged pairs, confusion, borderline-margin units.",
        http_route="/api/notebook/overlap",
    ),
    Surface(
        name="research-cycle",
        cli_path="research cycle",
        mcp_tool="research_cycle",
        description="Research cycle: the full pipeline with halt gates; promotion is human-gated.",
        http_route="/api/research/cycle",
    ),
    # The narrated demo: every surface runs the same pipeline; the CLI
    # narrates, http/mcp/socket return the receipt envelope (long-running,
    # synchronous — see contracts.catalogue_research).
    Surface(
        name="research-demo",
        cli_path="research demo",
        mcp_tool="research_demo",
        description="Narrated demo pipeline on the bundled demo corpus; long-running.",
        http_route="/api/research/demo",
    ),
    # -- release lifecycle (U5, P7, v6 §6): full cli+mcp+http parity --------
    Surface(
        name="release-assess",
        cli_path="release assess",
        mcp_tool="release_assess",
        description="Compose every release gate over current evidence; WRITES NO RELEASE.",
        http_route="/api/release/assess",
    ),
    Surface(
        name="release-request",
        cli_path="release request",
        mcp_tool="release_request",
        description="Open a draft release pinned to the current codebook content hash.",
        http_route="/api/release/request",
    ),
    Surface(
        name="release-review",
        cli_path="release review",
        mcp_tool="release_review",
        description="Review packet: evidence, failing/not_evaluable gates, waivers, next actions.",
        http_route="/api/release/review",
    ),
    Surface(
        name="release-execute",
        cli_path="release release",
        mcp_tool="release_execute",
        description="Evaluate + record gates, apply waivers, execute the release (approver).",
        http_route="/api/release/release",
    ),
    Surface(
        name="release-status",
        cli_path="release status",
        mcp_tool="release_status",
        description="Stage, release state, blockers, sufficiency flags, the next command.",
        http_route="/api/release/status",
    ),
    Surface(
        name="release-compare",
        cli_path="release compare",
        mcp_tool="release_compare",
        description="Diff two releases' manifests (codes, definitions, methods, metrics).",
        http_route="/api/release/compare",
    ),
    # -- ingest front door (Stage 5): full cli+mcp+http parity ---------------
    Surface(
        name="ingest-status",
        cli_path="ingest-status",
        mcp_tool="ingest_status",
        description="Recent ingest_runs ledger entries + degraded-chunk counts (honest history).",
        http_route="/api/ingest/status",
    ),
    Surface(
        name="ingest-reembed",
        cli_path="ingest-reembed",
        mcp_tool="ingest_reembed",
        description="Re-embed degraded (zero-vector) chunks once the provider is back.",
        http_route="/api/ingest/reembed",
    ),
    Surface(
        name="ingest-reingest",
        cli_path="ingest-reingest",
        mcp_tool="ingest_reingest",
        description="Bulk re-embed for a model switch; dry-run plan, resume, ledger row.",
        http_route="/api/ingest/reingest",
    ),
    # -- pipeline ingest ops (UI SPA Task 5a): the manifest gap closed -------
    Surface(
        name="ingest-directory",
        cli_path="ingest",
        mcp_tool="ingest_directory",
        description="Ingest the supported files under one directory in one walk.",
        http_route="/api/ingest/directory",
    ),
    Surface(
        name="ingest-url",
        cli_path="ingest-url",
        mcp_tool="ingest_url",
        description="Fetch (or crawl) a website and ingest its HTML pages.",
        http_route="/api/ingest/url",
    ),
    # Issue #716 async runs: poll one accepted run; runs live in server memory.
    Surface(
        name="ingest-run-status",
        cli_path="ingest-run-status",
        mcp_tool="ingest_run_status",
        description="Read one async ingest run: live state plus the final envelope.",
        http_route="/api/ingest/runs/{run_id}",
    ),
    # Multipart upload (ruling 4a): HTTP wire shape multipart; F3b socket method.
    Surface(
        name="ingest-upload",
        cli_path="",
        mcp_tool="",
        description="Upload one file by multipart form; the receipt is the standard envelope.",
        http_route="/api/ingest/upload",
        surfaces=("http", "socket"),
    ),
    # -- lifecycle UI ops (UI SPA Task 5b, issue #176): demo load + doctor ---
    Surface(
        name="demo-load",
        cli_path="demo-kb",
        mcp_tool="demo_load",
        description="Load the bundled sample corpus through the standard ingest pipeline.",
        http_route="/api/demo/load",
        surfaces=("cli", "mcp", "http", "socket"),
    ),
    Surface(
        name="doctor",
        cli_path="doctor",
        mcp_tool="doctor",
        description="Read-only diagnostics: profile, Postgres, Ollama, env vars, checks.",
        http_route="/api/doctor",
    ),
    # -- models family (W1-d; F3b adds the socket method per row) ----------
    Surface(
        name="models-pull",
        cli_path="models pull",
        mcp_tool="models_pull",
        description="Provision one model or extra; downloads resume; offline is a note.",
        http_route="/api/models/pull",
        surfaces=("cli", "mcp", "http", "socket"),
    ),
    Surface(
        name="models-list",
        cli_path="models list",
        mcp_tool="models_list",
        description="Known models with installed state, native width, RAM, disk.",
        http_route="/api/models",
        surfaces=("cli", "mcp", "http", "socket"),
    ),
    Surface(
        name="models-use",
        cli_path="models use",
        mcp_tool="models_use",
        description="Flip the configured model; refuses width mismatches.",
        http_route="/api/models/use",
        surfaces=("cli", "mcp", "http", "socket"),
    ),
    # -- lifecycle read lists (UI SPA Task 5b, spec B2): the GET rows -------
    Surface(
        name="projects-list",
        cli_path="research projects",
        mcp_tool="projects_list",
        description="List research projects, newest first (read-only).",
        http_route="/api/projects",
    ),
    Surface(
        name="codebooks-list",
        cli_path="codebook list",
        mcp_tool="codebooks_list",
        description="List codebook versions with labels, hashes, and dates (read-only).",
        http_route="/api/codebooks",
    ),
    Surface(
        name="codebook-proposals",
        cli_path="codebook proposals",
        mcp_tool="codebook_proposals",
        description="List proposed codes for the promote gate (read-only).",
        http_route="/api/codebook/proposals",
    ),
    Surface(
        name="coding-assignments",
        cli_path="coding assignments",
        mcp_tool="coding_assignments",
        description="List coding assignments for the review queue, with filters (read-only).",
        http_route="/api/coding/assignments",
    ),
    # -- topics layer (Wave 4): full cli+mcp+http parity ----------------------
    Surface(
        name="topics-build",
        cli_path="topics-build",
        mcp_tool="topics_build",
        description="Cluster stored chunk embeddings into topics (offline BERTopic).",
        http_route="/api/topics/build",
    ),
    Surface(
        name="topics-list",
        cli_path="topics-list",
        mcp_tool="topics_list",
        description="List the built topics with sizes, labels, and keywords.",
        http_route="/api/topics",
    ),
    # -- analysis program (Wave 0 skeleton): full cli+mcp+http parity --------
    Surface(
        name="topics-trends",
        cli_path="topics-trends",
        mcp_tool="topics_trends",
        description="Per-topic frequency series over binned document dates.",
        http_route="/api/topics/trends",
    ),
    Surface(
        name="labeling-build",
        cli_path="labeling-build",
        mcp_tool="labeling_build",
        description="Score the labeling functions and write the aggregated chunk labels.",
        http_route="/api/labeling/build",
    ),
    Surface(
        name="labeling-list",
        cli_path="labeling-list",
        mcp_tool="labeling_list",
        description="List the built chunk labels with probabilities.",
        http_route="/api/labeling",
    ),
    Surface(
        name="labeling-lfs",
        cli_path="labeling-lfs",
        mcp_tool="labeling_lfs",
        description="List the registered labeling functions with kinds and coverage.",
        http_route="/api/labeling/lfs",
    ),
    Surface(
        name="labeling-triage",
        cli_path="labeling-triage",
        mcp_tool="labeling_triage",
        description="Rank built labels with weak support into a human review queue.",
        http_route="/api/labeling/triage",
    ),
    Surface(
        name="labeling-gold-check",
        cli_path="labeling-gold-check",
        mcp_tool="labeling_gold_check",
        description="Score built labels against a gold dev set (PPI-corrected).",
        http_route="/api/labeling/gold-check",
    ),
    Surface(
        name="classification-build",
        cli_path="classification-build",
        mcp_tool="classification_build",
        description="Fit the few-shot classifier against a seed set; write predictions.",
        http_route="/api/classification/build",
    ),
    Surface(
        name="classification-list",
        cli_path="classification-list",
        mcp_tool="classification_list",
        description="List the built chunk predictions, bounded by limit.",
        http_route="/api/classification",
    ),
    Surface(
        name="analysis-backfill-dates",
        cli_path="analysis-backfill-dates",
        mcp_tool="analysis_backfill_dates",
        description="Backfill documents.document_date from chunk metadata (idempotent).",
        http_route="/api/analysis/backfill-dates",
    ),
    Surface(
        name="analyze-run",
        cli_path="analyze-run",
        mcp_tool="analyze_run",
        description="Run the composed corpus analysis and write the report.",
        http_route="/api/analyze",
    ),
    # -- analysis method register program (wave 2): full cli+mcp+http --------
    Surface(
        name="analysis-select-method",
        cli_path="analysis-select-method",
        mcp_tool="analysis_select_method",
        description="Rank the register's methods for a stated task (pure registry logic).",
        http_route="/api/analysis/select-method",
    ),
    # -- analysis question-routing program (wave 3): the question front door -
    Surface(
        name="analysis-route",
        cli_path="analysis-route",
        mcp_tool="analysis_route",
        description="Route a plain-language question to the right analysis method.",
        http_route="/api/analysis/route",
    ),
    # -- novice op-discovery program: the catalogue front door ---------------
    Surface(
        name="guide",
        cli_path="guide",
        mcp_tool="guide",
        description="Find the operation that fits a goal in plain words.",
        http_route="/api/guide",
    ),
    Surface(
        name="keyphrases-extract",
        cli_path="keyphrases-extract",
        mcp_tool="keyphrases_extract",
        description="Rank keyphrase candidates (tfidf, embedding, or llm variant).",
        http_route="/api/analysis/keyphrases-extract",
    ),
    Surface(
        name="lexical-classify",
        cli_path="lexical-classify",
        mcp_tool="lexical_classify",
        description="TF-IDF + logistic labels trained on the stored weak labels.",
        http_route="/api/analysis/lexical-classify",
    ),
    Surface(
        name="neighbors-classify",
        cli_path="neighbors-classify",
        mcp_tool="neighbors_classify",
        description="kNN vote labels over the labeled chunks, neighbors listed.",
        http_route="/api/analysis/neighbors-classify",
    ),
    Surface(
        name="centroids-classify",
        cli_path="centroids-classify",
        mcp_tool="centroids_classify",
        description="Nearest-centroid labels with recorded abstentions.",
        http_route="/api/analysis/centroids-classify",
    ),
    Surface(
        name="clusters-inspect",
        cli_path="clusters-inspect",
        mcp_tool="clusters_inspect",
        description="Cluster structure report: sizes, noise, exemplar chunk ids.",
        http_route="/api/analysis/clusters-inspect",
    ),
    Surface(
        name="duplicates-screen",
        cli_path="duplicates-screen",
        mcp_tool="duplicates_screen",
        description="Near-duplicate candidate pairs at a cosine threshold.",
        http_route="/api/analysis/duplicates-screen",
    ),
    Surface(
        name="outliers-rank",
        cli_path="outliers-rank",
        mcp_tool="outliers_rank",
        description="Chunks ranked by distance to the k-th nearest neighbor.",
        http_route="/api/analysis/outliers-rank",
    ),
    Surface(
        name="nli-classify",
        cli_path="nli-classify",
        mcp_tool="nli_classify",
        description="Zero-shot labels via entailment judgments per hypothesis.",
        http_route="/api/analysis/nli-classify",
    ),
    Surface(
        name="contradictions-screen",
        cli_path="contradictions-screen",
        mcp_tool="contradictions_screen",
        description="Candidate pairs the NLI model marks CONTRADICT, for human review.",
        http_route="/api/analysis/contradictions-screen",
    ),
    Surface(
        name="sentiment-screen",
        cli_path="sentiment-screen",
        mcp_tool="sentiment_screen",
        description="Preset lexicon sentiment screen (vote aggregation, honest note).",
        http_route="/api/analysis/sentiment-screen",
    ),
    Surface(
        name="active-learn-next",
        cli_path="active-learn-next",
        mcp_tool="active_learn_next",
        description="Rank stored predictions for the next human-labeling batch.",
        http_route="/api/analysis/active-learn-next",
    ),
    Surface(
        name="survey-openend-codes",
        cli_path="survey-openend-codes",
        mcp_tool="survey_openend_codes",
        description="Code open-ended survey answers per question (cluster, label, count).",
        http_route="/api/analysis/survey-openend-codes",
    ),
    Surface(
        name="usability-severity",
        cli_path="usability-severity",
        mcp_tool="usability_severity",
        description="Score findings with the fixed 0-4 severity rubric.",
        http_route="/api/analysis/usability-severity",
    ),
    Surface(
        name="emotion-tag",
        cli_path="emotion-tag",
        mcp_tool="emotion_tag",
        description="Tag chunks with the fixed eight-emotion set via entailment.",
        http_route="/api/analysis/emotion-tag",
    ),
    # -- core search op (the last surface it was missing): full cli+mcp+http --
    Surface(
        name="search",
        cli_path="search",
        mcp_tool="search",
        description="Hybrid vector + full-text search with the degraded envelope.",
        http_route="/api/search",
    ),
    # -- ask operation (UX program Wave 1): full cli+mcp+http parity ----------
    Surface(
        name="ask",
        cli_path="ask",
        mcp_tool="ask",
        description="Answer a question from retrieved evidence with cited sentences.",
        http_route="/api/ask",
    ),
    Surface(
        name="queue-enqueue",
        cli_path="queue-enqueue",
        mcp_tool="queue_enqueue",
        description="Queue one file for ingestion; repeat calls answer the existing row.",
        http_route="/api/queue/enqueue",
    ),
    Surface(
        name="queue-status",
        cli_path="queue-status",
        mcp_tool="queue_status",
        description="Show one queue row, or the pending and running rows.",
        http_route="/api/queue/status",
    ),
    Surface(
        name="queue-cancel",
        cli_path="queue-cancel",
        mcp_tool="queue_cancel",
        description="Cancel one pending or running queue row.",
        http_route="/api/queue/cancel",
    ),
    # -- Track C: the per-project raw-table ops. -------------------------
    Surface(
        name="project-provision",
        cli_path="project-provision",
        mcp_tool="project_provision",
        description="Create the raw table for one project slug (idempotent).",
        http_route="/api/project/provision",
    ),
    Surface(
        name="project-list",
        cli_path="project-list",
        mcp_tool="project_list",
        description="List provisioned project raw tables with row counts.",
        http_route="/api/project/list",
    ),
    Surface(
        name="project-drop",
        cli_path="project-drop",
        mcp_tool="project_drop",
        description="Drop one project raw table and its registry row.",
        http_route="/api/project/drop",
    ),
    Surface(
        name="project-claim",
        cli_path="project-claim",
        mcp_tool="project_claim",
        description="Claim one stored document into the named project.",
        http_route="/api/project/claim",
    ),
    Surface(
        name="project-claim-list",
        cli_path="project-claim-list",
        mcp_tool="project_claim_list",
        description="List the claims for a doc or project slug.",
        http_route="/api/project/claim-list",
    ),
    Surface(
        name="project-merge",
        cli_path="project-merge",
        mcp_tool="project_merge",
        description="Merge one source study's claims into a target project.",
        http_route="/api/project/merge",
    ),
    Surface(
        name="project-route",
        cli_path="project-route",
        mcp_tool="project_route",
        description="Get or set the tenant's active project binding.",
        http_route="/api/project/route",
    ),
    Surface(
        name="project-reference",
        cli_path="project-reference",
        mcp_tool="project_reference",
        description="List the documents one project references through its claims.",
        http_route="/api/project/reference",
    ),
    Surface(
        name="dedup-retro",
        cli_path="dedup-retro",
        mcp_tool="dedup_retro",
        description="Backfill missing content hashes and report duplicate groups.",
        http_route="/api/documents/dedup-retro",
    ),
    # -- UI manifest self-upgrade reads (issue #182, getOp ids) ------------
    Surface(
        name="documents-list",
        cli_path="list-documents",
        mcp_tool="list_documents",
        description="List ingested documents with chunk counts (read-only).",
        http_route="/api/documents",
    ),
    Surface(
        name="document-delete",
        cli_path="delete-document",
        mcp_tool="delete_document",
        description="Delete one document by ID; chunks and vectors cascade.",
        http_route="/api/documents/{doc_id}",
    ),
    Surface(
        name="document-tags",
        cli_path="get-document-tags",
        mcp_tool="get_document_tags",
        description="List one document's tags (read-only).",
        http_route="/api/documents/{doc_id}/tags",
    ),
    Surface(
        name="document-metadata",
        cli_path="get-metadata",
        mcp_tool="get_metadata",
        description="Read metadata rows by key or document (read-only).",
        http_route="/api/metadata",
    ),
    Surface(
        name="verify",
        cli_path="verify-answer",
        mcp_tool="verify_answer",
        description="Check each answer claim against the cited chunks.",
        http_route="/api/verify",
    ),
    Surface(
        name="search-similar",
        cli_path="search-similar",
        mcp_tool="search_similar",
        description="Find chunks similar to one stored chunk (vector distance).",
        http_route="/api/search/similar",
    ),
    # Degraded-mode wave 3 (G1): the vector-free lexical read pair.
    Surface(
        name="lexical-similar",
        cli_path="lexical-similar",
        mcp_tool="lexical_similar",
        description="Find chunks with similar words to one stored chunk.",
        http_route="/api/search/lexical-similar",
    ),
    Surface(
        name="lexical-duplicates",
        cli_path="lexical-duplicates",
        mcp_tool="lexical_duplicates",
        description="Rank chunks by near-duplicate word overlap.",
        http_route="/api/search/lexical-duplicates",
    ),
    Surface(
        name="search-context",
        cli_path="search-context",
        mcp_tool="search_context",
        description="Search with the surrounding context chunks attached.",
        http_route="/api/search/context",
    ),
    # -- calibrate family (issue #200): apply a profile lock's overrides ----
    # Write op: NEVER add it to SERVER_AUTO_APPROVE.
    Surface(
        name="calibrate-apply",
        cli_path="calibrate apply",
        mcp_tool="calibrate_apply",
        description="Copy a profile lock's proposed overrides into config.yaml.",
        http_route="/api/calibrate/apply",
    ),
    # -- chunk-coding ops (issue #350): the six routes the plugin reached
    #    only by hard-coded HTTP posts, plus the two hand-built reads; the
    #    embedding/pooling/batching rows are long ops (UI pins same ids).
    Surface(
        name="coding-embed-codebook",
        cli_path="coding embed-codebook",
        mcp_tool="coding_embed_codebook",
        description="Validate, embed, and load one codebook; answers its version id.",
        http_route="/api/coding/embed-codebook",
    ),
    Surface(
        name="coding-pool",
        cli_path="coding pool",
        mcp_tool="coding_pool",
        description="Run pooling (keyword hits, similarity) and coverage reconciliation.",
        http_route="/api/coding/pool",
    ),
    Surface(
        name="coding-code-batch",
        cli_path="coding code-batch",
        mcp_tool="coding_code_batch",
        description="Code a batch of (chunk, code) cells with confidence routing.",
        http_route="/api/coding/code-batch",
    ),
    Surface(
        name="coding-reliability",
        cli_path="coding reliability",
        mcp_tool="coding_reliability",
        description="Sample the coded corpus and compute alpha/kappa reliability.",
        http_route="/api/coding/reliability",
    ),
    Surface(
        name="coding-calibrate-floors",
        cli_path="coding calibrate-floors",
        mcp_tool="coding_calibrate_floors",
        description="Calibrate one code's pool/residual floors from labeled chunks.",
        http_route="/api/coding/calibrate-floors",
    ),
    Surface(
        name="coding-saturation",
        cli_path="coding saturation",
        mcp_tool="coding_saturation",
        description="Report the ISR saturation signal and the batch stop rule.",
        http_route="/api/coding/saturation",
    ),
    Surface(
        name="coding-status",
        cli_path="coding status",
        mcp_tool="coding_status",
        description="Corpus counts, saturation ratio, coverage by disposition, routes.",
        http_route="/api/coding/status",
    ),
    Surface(
        name="coding-export",
        cli_path="coding export",
        mcp_tool="coding_export",
        description="Accepted codes joined with chunk text and document source, as rows.",
        http_route="/api/coding/export",
    ),
    Surface(
        name="prompt-render",
        cli_path="coding prompt-render",
        mcp_tool="prompt_render",
        description="Render one registry prompt; answers the text and its digest.",
        http_route="/api/coding/prompt-render",
    ),
    Surface(
        name="coding-prompt-test",
        cli_path="coding prompt-test",
        mcp_tool="coding_prompt_test",
        description="Run one prompt template over sample units; summarize coder decisions.",
        http_route="/api/coding/prompt-test",
    ),
    # -- event-store health (issue #350): one op, four SQL queries replaced --
    Surface(
        name="events-summary",
        cli_path="events",
        mcp_tool="events_summary",
        description="Event counts by topic, checkpoints, dead letters, runs (read-only).",
        http_route="/api/events/summary",
    ),
)

# --------------------------------------------------------------------------
# Harness wrappers: the generated command pack
# --------------------------------------------------------------------------

# The wrapper bodies live in surface_wrappers.py (stdlib-only); this file
# loads it by path, like its own consumers do, so the zero-import rule holds.

_wrappers_spec = importlib.util.spec_from_file_location(
    "corpus_kb._surface_wrappers", _Path(__file__).parents[1] / "surface_wrappers.py"
)
assert _wrappers_spec is not None and _wrappers_spec.loader is not None
_wrappers_mod = importlib.util.module_from_spec(_wrappers_spec)
_wrappers_spec.loader.exec_module(_wrappers_mod)

Wrapper = _wrappers_mod.Wrapper
WRAPPERS = _wrappers_mod.WRAPPERS

ACTIVE_WRAPPERS: tuple[Wrapper, ...] = tuple(w for w in WRAPPERS if not w.planned)

# The claudemd renderer (pure move): loaded BY PATH like the wrappers
# above, so this module stays stdlib-only (the agent config job; r9).
_claudemd_spec = importlib.util.spec_from_file_location(
    "corpus_kb._registry_claudemd", _Path(__file__).parents[1] / "registry/claudemd.py"
)
assert _claudemd_spec is not None and _claudemd_spec.loader is not None
_claudemd_mod = importlib.util.module_from_spec(_claudemd_spec)
_claudemd_spec.loader.exec_module(_claudemd_mod)

# Description MUST byte-match the mcp-configs/*.json entries (check_agent_configs).
SERVER_NAME = "corpus-kb"
SERVER_DESCRIPTION = (
    "Local knowledge base for files, transcripts, and code. "
    "Search, ingest, and analyze on your own machine."
)
SERVER_COMMAND = "corpus-kb"
SERVER_ARGS: tuple[str, ...] = ("--transport", "stdio")
# autoApprove for the emitted editor templates (novice-UX W3c): ONE
# registry-derived set. A tool is auto-approvable only when it performs
# NO store write under ANY declared parameter; AUTO_APPROVE_WRITE_TOOLS
# names the write side, and the lockstep test pins the set both ways.
AUTO_APPROVE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        # ingest writes: documents, chunks, vectors, entities, relations
        "ingest_text",
        "ingest_file",
        "ingest_directory",
        "ingest_url",
        "research_ingest",
        "research_ingest_transcript",
        "ingest_reembed",
        "ingest_reingest",
        "research_cycle",
        "research_demo",
        "demo_load",
        # store writes: rows, tables, graph, queue, lifecycle decisions
        "delete_document",
        "add_entity",
        "add_relation",
        "extraction_tune",
        "conflicts_scan",
        "conflicts_resolve",
        "beliefs_current",
        "labeling_build",
        "classification_build",
        "topics_build",
        "topics_trends",
        "analysis_backfill_dates",
        "analyze_run",
        "analysis_embed_meta",
        "project_provision",
        "project_drop",
        "project_claim",
        "project_merge",
        "project_route",
        "queue_enqueue",
        "queue_cancel",
        "codebook_promote",
        "coding_embed_codebook",
        "coding_code_batch",
        "coding_calibrate_floors",
        "coding_run",
        "inductive_run",
        "review_execute",
        "calibrate_apply",
        "release_request",
        "release_review",
        "release_execute",
        # dedup-retro backfill writes document_content_sha rows
        "dedup_retro",
        # models family (perf program W1-d): a pull downloads and a
        # use flips the config — side effects, never auto-approved.
        "models_pull",
        "models_use",
    }
)

SERVER_AUTO_APPROVE: tuple[str, ...] = (
    "active_learn_next",
    "analysis_route",
    "analysis_select_method",
    "ask",
    "beliefs_compare",
    "beliefs_predict",
    "beliefs_timeline",
    "centroids_classify",
    "classification_list",
    "clusters_inspect",
    "codebook_proposals",
    "codebooks_list",
    "coding_assignments",
    "coding_export",
    "coding_pool",
    "coding_prompt_test",
    "coding_reliability",
    "coding_saturation",
    "coding_status",
    "conflicts_list",
    "contradictions_screen",
    "doctor",
    "duplicates_screen",
    "emotion_tag",
    "events_summary",
    "get_document_tags",
    "get_entity_relations",
    "get_metadata",
    "graph_neighbors",
    "graph_traverse",
    "guide",
    "ingest_run_status",
    "ingest_status",
    "keyphrases_extract",
    "labeling_gold_check",
    "labeling_lfs",
    "labeling_list",
    "labeling_triage",
    "lexical_classify",
    "lexical_duplicates",
    "lexical_similar",
    "list_documents",
    "models_list",
    "neighbors_classify",
    "nli_classify",
    "notebook_ask",
    "notebook_evidence",
    "notebook_overlap",
    "notebook_uncoded",
    "outliers_rank",
    "project_claim_list",
    "project_list",
    "project_reference",
    "projects_list",
    "prompt_render",
    "query",
    "queue_status",
    "release_assess",
    "release_compare",
    "release_status",
    "research_report",
    "search",
    "search_context",
    "search_graph",
    "search_similar",
    "sentiment_screen",
    "statements_list",
    "statements_logic",
    "statements_merge",
    "statements_saturation",
    "statements_timeline",
    "survey_openend_codes",
    "topics_list",
    "usability_severity",
    "verify_answer",
)

# Marker fences for the generated .claude/CLAUDE.md research-commands section.
CLAUDEMD_START = _claudemd_mod.CLAUDEMD_START
CLAUDEMD_END = _claudemd_mod.CLAUDEMD_END


def claudemd_section() -> str:
    """Render the research-commands section injected into .claude/CLAUDE.md."""
    return _claudemd_mod.claudemd_section(SURFACES, ACTIVE_WRAPPERS, WRAPPERS)
