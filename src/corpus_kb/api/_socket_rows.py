"""Spec rows for the mechanical socket arms (pure data): one row per
pool-and-call op (lazy import, pool slot, strict coercion, issue #238).
"""

from __future__ import annotations

from corpus_kb.api._socket_rows_coding import CODING_SPECS, EVENTS_SPECS
from corpus_kb.api._socket_rows_labeling import LABELING_SPECS
from corpus_kb.api._socket_rows_query import QUERY_SPECS
from corpus_kb.api._socket_rows_reingest import REINGEST_SPECS
from corpus_kb.api._socket_specs import (
    _INGEST_URL_OPTS,
    _INGEST_WALK_OPTS,
    INGEST_RUNS_SPEC,
    _Opt,
    _Spec,
)

_INGEST = "corpus_kb.tools.ingest_tools"
_INGEST_S = "corpus_kb.tools.ingest_surface_tools"
_TOPICS = "corpus_kb.tools.topics_tools"
_CLASS = "corpus_kb.tools.classification_tools"
_ANALYSIS = "corpus_kb.tools.analysis_tools"
_STMT = "corpus_kb.tools.statements_tools"
_CONF = "corpus_kb.tools.conflicts_tools"
_QUEUE = "corpus_kb.tools.queue_tools"
_PROJECT = "corpus_kb.tools.project_tools"
_MERGE = "corpus_kb.tools.merge_tools"
_ROUTE = "corpus_kb.tools.route_tools"
_CLAIM_OPTS = (_Opt("doc_id", "str"), _Opt("slug", "sdef", ""))
_MERGE_OPTS = (_Opt("source_slug", "sdef", ""), _Opt("target_slug", "sdef", ""))
_BELIEFS = "corpus_kb.tools.beliefs_tools"
_KEY = "corpus_kb.tools.keyphrase_tools"
_LEX = "corpus_kb.tools.lexical_tools"
_NEIGH = "corpus_kb.tools.neighbor_tools"
_CENT = "corpus_kb.tools.centroid_tools"
_CLUST = "corpus_kb.tools.cluster_tools"
_VSCREEN = "corpus_kb.tools.vector_screen_tools"
_NLI = "corpus_kb.tools.nli_tools"
_SENT = "corpus_kb.tools.sentiment_tools"
_SURVEY = "corpus_kb.tools.uxr_survey_codes"
_UXRM = "corpus_kb.tools.uxr_method_tools"
_ACTIVE = "corpus_kb.tools.active_learn_tools"
_MEMBED = "corpus_kb.tools.meta_embed_tools"
_ASK = "corpus_kb.tools.ask_tools"
_GRAPH = "corpus_kb.tools.graph_read_tools"
_SEARCH = "corpus_kb.tools.search_tools"
_TAG = "corpus_kb.tools.tag_tools"

# Mechanical arms: pool fetch + strict coercion, said once in _spec_arm.
_SPECS: dict[str, _Spec] = {
    "ingest_directory": _Spec(
        _INGEST,
        "ingest_directory",
        pool_pos=1,
        positional=(_Opt("directory_path", "req"),),
        opts=(*_INGEST_WALK_OPTS, _Opt("wait", "bool", True), _Opt("scope", "raw")),
    ),
    "ingest_url": _Spec(
        _INGEST,
        "ingest_url",
        pool_pos=1,
        positional=(_Opt("url", "req"),),
        opts=(*_INGEST_URL_OPTS, _Opt("wait", "bool", True)),
    ),
    "ingest_status": _Spec(
        _INGEST_S, "ingest_status", opts=(_Opt("limit", "int", 20), _Opt("project_id", "str"))
    ),
    "ingest_reembed": _Spec(
        _INGEST_S, "ingest_reembed", opts=(_Opt("limit", "int"), _Opt("doc_id", "raw"))
    ),
    "delete_document": _Spec(
        _INGEST, "delete_document", pool_pos=1, positional=(_Opt("document_id", "req"),)
    ),
    "topics_build": _Spec(_TOPICS, "topics_build"),
    "topics_list": _Spec(_TOPICS, "topics_list", opts=(_Opt("limit", "int", 50),)),
    "topics_trends": _Spec(_TOPICS, "topics_trends", opts=(_Opt("bins", "int"),)),
    "classification_build": _Spec(_CLASS, "classification_build", opts=(_Opt("seed_file", "str"),)),
    "classification_list": _Spec(_CLASS, "classification_list", opts=(_Opt("limit", "int", 50),)),
    "analysis_backfill_dates": _Spec(_ANALYSIS, "analysis_backfill_dates"),
    "analyze_run": _Spec(_ANALYSIS, "analyze_run", opts=(_Opt("output", "str"),)),
    "keyphrases_extract": _Spec(
        _KEY,
        "keyphrases_extract",
        opts=(_Opt("variant", "sdef", "tfidf"), _Opt("limit", "int", 20), _Opt("chunk_ids", "raw")),
    ),
    "lexical_classify": _Spec(_LEX, "lexical_classify", opts=(_Opt("chunk_ids", "raw"),)),
    "neighbors_classify": _Spec(
        _NEIGH, "neighbors_classify", opts=(_Opt("k", "int", 5), _Opt("chunk_ids", "raw"))
    ),
    "centroids_classify": _Spec(
        _CENT,
        "centroids_classify",
        opts=(_Opt("abstain_margin", "float", 0.05), _Opt("chunk_ids", "raw")),
    ),
    "clusters_inspect": _Spec(
        _CLUST,
        "clusters_inspect",
        opts=(_Opt("min_cluster_size", "int"), _Opt("sample_cap", "int")),
    ),
    "duplicates_screen": _Spec(
        _VSCREEN,
        "duplicates_screen",
        opts=(_Opt("threshold", "float", 0.98), _Opt("limit", "int", 100)),
    ),
    "outliers_rank": _Spec(
        _VSCREEN, "outliers_rank", opts=(_Opt("k", "int", 10), _Opt("limit", "int", 20))
    ),
    "contradictions_screen": _Spec(
        _NLI,
        "contradictions_screen",
        opts=(_Opt("candidate_k", "int", 5), _Opt("limit", "int", 50), _Opt("model", "str")),
    ),
    "sentiment_screen": _Spec(
        _SENT, "sentiment_screen", opts=(_Opt("chunk_ids", "raw"), _Opt("limit", "int"))
    ),
    "survey_openend_codes": _Spec(
        _SURVEY,
        "survey_openend_codes",
        opts=(_Opt("chunk_ids", "raw"), _Opt("min_cluster_size", "int")),
    ),
    "usability_severity": _Spec(
        _UXRM, "usability_severity", opts=(_Opt("chunk_ids", "raw"), _Opt("limit", "int"))
    ),
    "emotion_tag": _Spec(
        _UXRM,
        "emotion_tag",
        opts=(_Opt("chunk_ids", "raw"), _Opt("limit", "int", 50), _Opt("model", "str")),
    ),
    "active_learn_next": _Spec(
        _ACTIVE,
        "active_learn_next",
        opts=(_Opt("strategy", "sdef", "margin"), _Opt("batch", "int", 10)),
    ),
    "analysis_embed_meta": _Spec(_MEMBED, "analysis_embed_meta", opts=(_Opt("kinds", "str"),)),
    "statements_list": _Spec(
        _STMT,
        "statements_list",
        opts=(_Opt("template_id", "str"), _Opt("document_id", "str"), _Opt("limit", "int", 50)),
    ),
    "statements_timeline": _Spec(
        _STMT, "statements_timeline", opts=(_Opt("text_query", "str"), _Opt("limit", "int", 200))
    ),
    "statements_saturation": _Spec(
        _STMT,
        "statements_saturation",
        opts=(_Opt("project_id", "str"), _Opt("template_id", "str")),
    ),
    "statements_merge": _Spec(
        _STMT,
        "statements_merge",
        opts=(
            _Opt("project_id", "str"),
            _Opt("template_id", "str"),
            _Opt("write", "bool", False),
        ),
    ),
    "statements_logic": _Spec(
        _STMT,
        "statements_logic",
        opts=(
            _Opt("operator", "str"),
            _Opt("statement_a", "str"),
            _Opt("statement_b", "str"),
        ),
    ),
    "conflicts_scan": _Spec(_CONF, "conflicts_scan"),
    "conflicts_list": _Spec(
        _CONF, "conflicts_list", opts=(_Opt("verdict", "str"), _Opt("limit", "int", 50))
    ),
    "conflicts_resolve": _Spec(
        _CONF,
        "conflicts_resolve",
        opts=(
            _Opt("conflict_id", "sdef", ""),
            _Opt("resolved_verdict", "sdef", ""),
            _Opt("resolved_by", "sdef", ""),
        ),
    ),
    "beliefs_current": _Spec(
        _BELIEFS,
        "beliefs_current",
        opts=(_Opt("subject", "str"), _Opt("limit", "int", 50), _Opt("rebuild", "bool", True)),
    ),
    "beliefs_timeline": _Spec(
        _BELIEFS,
        "beliefs_timeline",
        opts=(_Opt("subject", "str"), _Opt("relation", "str"), _Opt("object", "str")),
    ),
    "beliefs_predict": _Spec(
        _BELIEFS,
        "beliefs_predict",
        opts=(_Opt("subject", "str"), _Opt("relation", "str"), _Opt("object", "str")),
    ),
    "beliefs_compare": _Spec(_BELIEFS, "beliefs_compare", opts=(_Opt("subject", "str"),)),
    "queue_enqueue": _Spec(
        _QUEUE,
        "queue_enqueue",
        opts=(
            _Opt("path", "sdef", ""),
            _Opt("title", "str"),
            _Opt("profile", "str"),
            _Opt("strategy_config", "raw"),
            _Opt("project_id", "str"),
        ),
    ),
    "queue_status": _Spec(
        _QUEUE, "queue_status", opts=(_Opt("queue_id", "str"), _Opt("limit", "int", 50))
    ),
    "queue_cancel": _Spec(_QUEUE, "queue_cancel", opts=(_Opt("queue_id", "sdef", ""),)),
    # -- Track C: the per-project raw-table ops --
    "project_provision": _Spec(
        _PROJECT,
        "project_provision",
        opts=(_Opt("slug", "sdef", ""), _Opt("project_id", "str")),
    ),
    "project_list": _Spec(_PROJECT, "project_list"),
    "project_drop": _Spec(_PROJECT, "project_drop", opts=(_Opt("slug", "sdef", ""),)),
    "project_claim": _Spec(_PROJECT, "project_claim", opts=_CLAIM_OPTS),
    "project_claim_list": _Spec(_PROJECT, "project_claim_list", opts=_CLAIM_OPTS),
    "project_merge": _Spec(_MERGE, "project_merge", opts=_MERGE_OPTS),
    "project_route": _Spec(
        _ROUTE,
        "project_route",
        opts=(_Opt("slug", "sdef", ""),),
    ),
    "project_reference": _Spec(_ROUTE, "project_reference", opts=(_Opt("slug", "sdef", ""),)),
    "dedup_retro": _Spec(_ROUTE, "dedup_retro", opts=(_Opt("scope", "sdef", ""),)),
    "ask": _Spec(
        _ASK,
        "ask",
        pool_kw="pg_pool",
        positional=(_Opt("query", "sdef", ""),),
        opts=(_Opt("k", "int"), _Opt("scope", "raw")),
    ),
    "search_graph": _Spec(
        _GRAPH,
        "search_graph",
        positional=(_Opt("query", "sdef", ""),),
        opts=(_Opt("entity_type", "raw"), _Opt("limit", "int", 100)),
    ),
    # -- issue #182 read ops: the search pair and the tag/metadata reads --
    "search_similar": _Spec(
        _SEARCH,
        "search_similar",
        positional=(_Opt("chunk_id", "req"),),
        opts=(_Opt("k", "int", 10), _Opt("scope", "raw")),
    ),
    "search_context": _Spec(
        _SEARCH,
        "search_context",
        positional=(_Opt("query", "sdef", ""),),
        opts=(_Opt("k", "int", 5), _Opt("context_chunks", "int", 2), _Opt("scope", "raw")),
    ),
    "get_document_tags": _Spec(_TAG, "get_document_tags", positional=(_Opt("doc_id", "req"),)),
    "get_metadata": _Spec(_TAG, "get_metadata", opts=(_Opt("key", "str"), _Opt("doc_id", "raw"))),
    "get_entity_relations": _Spec(
        _GRAPH,
        "get_entity_relations",
        positional=(_Opt("entity_id", "req"),),
        opts=(_Opt("limit", "int"),),
    ),
    "graph_neighbors": _Spec(
        _GRAPH,
        "graph_neighbors",
        positional=(_Opt("entity_id", "req"),),
        opts=(
            _Opt("hops", "int", 1),
            _Opt("direction", "sdef", "both"),
            _Opt("relation_types", "raw"),
            _Opt("entity_types", "raw"),
            _Opt("limit", "int", 100),
        ),
    ),
    "graph_traverse": _Spec(
        _GRAPH,
        "graph_traverse",
        positional=(_Opt("entity_id", "req"),),
        opts=(
            _Opt("max_depth", "int"),
            _Opt("relation_types", "raw"),
            _Opt("entity_types", "raw"),
            _Opt("limit", "int", 100),
        ),
    ),
}

# Issue #716: the async run poll's spec lives in _socket_specs (line ceiling).
_SPECS["ingest_run_status"] = INGEST_RUNS_SPEC
_SPECS.update(LABELING_SPECS)
_SPECS.update(CODING_SPECS)
_SPECS.update(EVENTS_SPECS)
_SPECS.update(REINGEST_SPECS)  # U3 (#202): split module keeps this file small
_SPECS.update(QUERY_SPECS)  # degraded-mode W3: the lexical read pair
