"""Shared success-envelope key tuples and additive-key sets for the catalogue.

Guaranteed-on-success keys only in the tuples: conditional keys (embed_note,
embedding_note, empty_reason, shadow_*) are deliberately absent, so the
parity gate's subset check holds for every outcome the surfaces return.
"""

from __future__ import annotations

from corpus_kb.contracts.handoff import HANDOFF_ENVELOPE_KEY

# Shared ingest pipeline (tools/ingest_common.py run_pipeline).
# ``pg_chunk_total`` is the document's whole stored chunk count; it stays
# honest when a re-run inserts nothing (issue #222). ``pg_chunk_count``
# keeps its old meaning: chunks this run wrote or rewrote.
INGEST_ENVELOPE = (
    "status",
    "document_id",
    "path",
    "source_type",
    "size_bytes",
    "chunk_count",
    "entity_count",
    "relation_count",
    "pg_chunk_count",
    "pg_chunk_total",
    "pg_vector_count",
    "degraded",
    "extractor_id",
    "extraction",
    "entities",
    "errors",
    "run_id",
    "embedding_mode",
    "statements",
    "profile",
    # W5-4 (spec s3): workspace attribution - guaranteed on every success
    # envelope; scope is "project" or "none".
    "project_slug",
    "project_scope",
)

# Shared search family (QueryHandler.handle_search_with_meta serialized by
# handlers/query_integrity.py envelope_to_payload). Storage-portability §6:
# every engine states which index machinery served the search. The
# conditional ``vector_index_note`` / ``lexical_index_note`` keys are
# deliberately absent (the embedding_mode/embedding_note contract shape).
SEARCH_ENVELOPE = (
    "status",
    "result",
    "degraded_excluded",
    "vector_index_mode",
    "lexical_index_mode",
    "meta_hits",
    # W5-5 project lens - guaranteed keys (spec s3).
    "project_scope",
    "active_project",
)

# Issue #136 multi-query retrieval (retrieval.multi_query, default OFF):
# ``query_rewrites`` appears on the search envelope ONLY when the flag is
# on and the rewriter produced variants. Value: the rewrites actually used,
# in fusion order — the honest receipt that multi-query fusion ran. The
# ask family carries the same receipt INSIDE ``result`` (its top-level
# key-set is unchanged), so only the search row declares an extra here.
MULTI_QUERY_KEYS = frozenset({"query_rewrites"})

# Declared additive HTTP/socket wrapper over the shared envelope: the
# command handler attaches the audit aggregate to successful ingests and
# deletes. ``event_sourcing_error`` appears only when the audit write
# failed after a successful pipeline.
AGGREGATE_EXTRA = frozenset({"aggregate_id", "aggregate_version", "event_sourcing_error"})

# W8-2: the degraded key family rides the research batch envelope and the
# cycle receipt (the search family's {count, reasons} shape).
RESEARCH_INGEST_KEYS = (
    "status",
    "files_found",
    "ingested",
    "skipped",
    "errors",
    "results",
    "degraded_excluded",
)
RESEARCH_CYCLE_KEYS = (
    "status",
    "exit_code",
    "gate",
    "checkpoint_kind",
    "resume_hint",
    "degraded_excluded",
)

# Wave 4 validation modes (tools/pipeline/validate.py): the ``validation``
# summary key appears ONLY when a caller passes validate="advisory" (the
# default "off" keeps the envelope byte-identical). Calibrate records the
# same report in the ingest_runs.stages ledger, not the envelope.
VALIDATION_KEYS = frozenset({"validation"})

# Wave 4 MinHash near-duplicate dedup (ingestion/dedup.py, opt-in via
# ``ingestion.dedup: minhash``): the dropped chunk ids appear ONLY when the
# config gate is on, so the default envelope stays byte-identical.
DEDUP_KEYS = frozenset({"dedup_dropped"})

# Per-book title (issue #222): the result ``title`` key appears ONLY when a
# caller (the queue worker) set ``ingestion.title``, so the default envelope
# stays byte-identical. documents.title is the durable channel.
TITLE_KEYS = frozenset({"title"})

# Textbook window summary: the ``textbook`` key appears ONLY when the
# resolved strategy ran its windowed parse. Value: {parser, cache_hits,
# cache_misses, pages, warning_count}. The default envelope stays
# byte-identical.
TEXTBOOK_KEYS = frozenset({"textbook"})

# Per-run token accounting (issue #198): the ``token_usage`` key appears
# ONLY when a backend reported usage during the run. Today that is the
# Ollama embedder (its embed responses carry a prompt token count); pgml,
# the local late-chunking stack, and the fake embedder report nothing, so
# their envelopes keep the byte-identical shape. Value:
# {"embed": {"provider", "embedded_texts", "cached_texts"}}, plus
# "prompt_tokens" when the provider reported one. Extractor and reranker
# sections stay absent until a backend reports them.
TOKEN_KEYS = frozenset({"token_usage"})

# Ingest-end saturation report (2026-12-26 round): the ``coverage`` key rides
# EVERY completed ingest envelope, on every backend and every strategy. Value:
# {raw_word_count, embedded_prompt_tokens, compression_ratio,
# compression_ratio_unit, drop_ledger, near_dup_share, near_dup_sampled,
# boilerplate_share, linked_section_share, component_count,
# largest_component_share}. Record-only this round: no gate binds to it at
# ingest; the proposed thresholds live in the eval evidence doc.
COVERAGE_KEYS = frozenset({"coverage"})

# Declared visibility (ingest_url only): the ``visibility`` key appears on
# the aggregate envelope ONLY when the caller declared one. Value: the
# stamped value itself ("public" or "internal"), so every surface answers
# what the pages carry and the parity gate sees a dropped forwarder.
VISIBILITY_KEYS = frozenset({"visibility"})

# Demo-load receipt (``demo_kb.load_demo_kb``; momus F8 close-out): the
# house top-level shape is always these two keys, on every outcome.
DEMO_ENVELOPE = ("status", "result")

# The conditional keys INSIDE ``result`` (the ask-family shape: the
# top-level key set stays fixed). ``degraded`` is ``True`` when an
# ingested file carries no usable vectors; the key appears only on a
# degraded run (#415). ``failures`` maps file name to failure text on a
# partial run. Both are absent on a clean run. A receipt that grows a
# conditional key outside DEMO_KEYS fails the parity gate's declaration
# pin (tests/test_surface_parity_deep.py).
DEMO_KEYS = frozenset({"degraded", "failures"})

# W10 (degraded program): the agent handoff rides the dead-generate
# envelopes of the slice's pinned nine-op set. Eight of the nine have a
# dead-generate site in the tree; ``usability_severity`` is lexical-only
# (tools/uxr_severity.py) with NO generate step, so it never fires the
# key — recorded here and pinned in
# tests/test_handoff.py::test_handoff_family_registration (this file's
# pin comment cites the gate; the parity file is ceiling-capped, so the
# pin lives in tests/test_handoff.py). The key appears ONLY when the
# op's generate step is dead, so it stays off the guaranteed-on-success
# tuples (the rule at the top of this file). The value is the pinned
# five-key contract built by contracts/handoff.py; HANDOFF_KEYS derives
# from that module's HANDOFF_ENVELOPE_KEY, the one string every attach
# site writes. The shared handler adds the key on every surface alike,
# so per the routing row's rule the family takes NO per-surface extras.
HANDOFF_KEYS = frozenset({HANDOFF_ENVELOPE_KEY})
