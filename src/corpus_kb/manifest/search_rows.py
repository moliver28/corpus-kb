"""Manifest rows for the search family (latency pass Wave 3).

Seven catalogue operations (``family="search"``), one adapter row each,
mined from the hand-written adapters they replace (``cli_search``,
``cli_query``, ``cli_lexical_reads``, ``api/routes_search``, the socket
arms in ``api/_socket_arms``). All CLI help text is byte-identical to the
replaced modules. Registry-first: every ``op`` name and parameter is
validated against the catalogue at import (``validate_rows``).

The four mechanical socket arms (search_similar, search_context, the
lexical pair) were already data rows in ``api._socket_rows`` and
``api._socket_rows_query``; they stay there. This file's rows drive the
CLI flows, the seven HTTP routes, and the three domain-command socket
arms (search, query, verify_answer).
"""

from __future__ import annotations

from corpus_kb.manifest.model import OpRow, ParamRow

_SCOPE_HELP = "Project lens: a project slug, or all for the whole pool"
_QUERY_ARG_HELP = "What to look for in the knowledge base"
_CHUNK_ARG_HELP = "The chunk UUID to search around"
_K_ROWS_HELP = "How many rows to return (default: 10)"

SEARCH_ROWS: tuple[OpRow, ...] = (
    OpRow(
        op="search",
        params=(
            ParamRow(
                "query", binding="req", cli_style="arg", cli_pos=True, cli_help=_QUERY_ARG_HELP
            ),
            ParamRow(
                "k",
                coerce="int",
                cli_style="opt",
                cli_min=1,
                cli_help="How many hits to return (default: the reranking.return_top_k setting)",
            ),
            ParamRow(
                "source_type",
                cli_style="opt",
                cli_help="Filter by document type (for example text or transcript)",
            ),
            ParamRow("self_query"),
            ParamRow("scope", cli_style="opt", cli_help=_SCOPE_HELP),
            ParamRow("tenant_id", binding="tenant"),
        ),
        model="SearchQuery",
        handler_get="corpus_kb.handlers.query_handler:get_query_handler",
        handler_method="handle_search_with_meta",
        module="corpus_kb.tools.search_tools",
        fn="search",
        wrap="payload",
        command="search",
        renderer="search",
        label="search",
    ),
    OpRow(
        op="search_similar",
        params=(
            ParamRow(
                "chunk_id", binding="req", cli_style="arg", cli_pos=True, cli_help=_CHUNK_ARG_HELP
            ),
            ParamRow(
                "k",
                default=10,
                coerce="int",
                cli_style="opt",
                cli_min=1,
                cli_help="How many neighbors to return (default: 10)",
            ),
            ParamRow("scope", cli_style="opt", cli_help=_SCOPE_HELP),
            ParamRow("tenant_id", binding="tenant"),
        ),
        module="corpus_kb.tools.search_tools",
        fn="search_similar",
        wrap="raw",
        command="search-similar",
        label="search-similar",
    ),
    OpRow(
        op="search_context",
        params=(
            ParamRow(
                "query", binding="req", cli_style="arg", cli_pos=True, cli_help=_QUERY_ARG_HELP
            ),
            ParamRow(
                "k",
                default=5,
                coerce="int",
                cli_style="opt",
                cli_min=1,
                cli_help="How many hits to return (default: 5)",
            ),
            ParamRow("context_chunks", default=2, coerce="int"),
            ParamRow("scope", cli_style="opt", cli_help=_SCOPE_HELP),
            ParamRow("tenant_id", binding="tenant"),
        ),
        model="SearchContextQuery",
        handler_get="corpus_kb.handlers.query_handler:get_query_handler",
        handler_method="handle_search_context_with_meta",
        module="corpus_kb.tools.search_tools",
        fn="search_context",
        wrap="context",
        command="search-context",
        label="search-context",
    ),
    OpRow(
        op="query",
        params=(
            ParamRow(
                "query",
                binding="req",
                cli_style="arg",
                cli_pos=True,
                cli_help="The question to route and answer",
            ),
            ParamRow(
                "k",
                coerce="int",
                cli_style="opt",
                cli_min=1,
                cli_help="How many hits per backend",
            ),
            ParamRow("tenant_id", binding="tenant"),
        ),
        model="RoutedQuery",
        handler_get="corpus_kb.handlers.router_handler:get_router_handler",
        handler_method="handle_routed_query",
        module="corpus_kb.tools.query_tools",
        fn="query",
        wrap="trace",
        span="SPAN_ROUTE",
        cli_pool="kw_pg_pool",
        command="query",
        renderer="query",
        label="query",
        exit_map="success_only",
    ),
    OpRow(
        op="verify_answer",
        params=(
            ParamRow(
                "answer",
                binding="getdef",
                default="",
                cli_style="arg",
                cli_pos=True,
                cli_help="The answer text to verify",
            ),
            ParamRow(
                "chunk_ids",
                binding="getdef",
                default=[],
                coerce="str_list",
                cli_style="listopt",
                cli_flag="--chunk-id",
                cli_help="A cited chunk UUID (repeatable)",
            ),
        ),
        model="VerifyAnswerQuery",
        handler_get="corpus_kb.handlers.query_handler:get_query_handler",
        handler_method="handle_verify_answer",
        module="corpus_kb.tools.query_tools",
        fn="verify_answer",
        wrap="trace_nn",
        span="SPAN_VERIFY_ANSWER",
        command="verify-answer",
        renderer="verify",
        label="verify-answer",
        exit_map="success_only",
    ),
    OpRow(
        op="lexical_similar",
        params=(
            ParamRow(
                "chunk_id", binding="req", cli_style="arg", cli_pos=True, cli_help=_CHUNK_ARG_HELP
            ),
            ParamRow(
                "k", default=10, coerce="int", cli_style="opt", cli_min=1, cli_help=_K_ROWS_HELP
            ),
            ParamRow("tenant_id", binding="tenant"),
        ),
        module="corpus_kb.tools.lexical_similar_tools",
        fn="lexical_similar",
        wrap="raw",
        cli_config=False,
        command="lexical-similar",
        renderer="lexical",
        label="lexical",
        exit_map="lexical",
    ),
    OpRow(
        op="lexical_duplicates",
        params=(
            ParamRow(
                "k", default=10, coerce="int", cli_style="opt", cli_min=1, cli_help=_K_ROWS_HELP
            ),
            ParamRow("tenant_id", binding="tenant"),
        ),
        module="corpus_kb.tools.lexical_similar_tools",
        fn="lexical_duplicates",
        wrap="raw",
        cli_config=False,
        command="lexical-duplicates",
        renderer="lexical",
        label="lexical",
        exit_map="lexical",
    ),
)

ROWS_BY_OP: dict[str, OpRow] = {row.op: row for row in SEARCH_ROWS}

# The domain-command rows: the HTTP routes and socket arms these drive.
DOMAIN_ROWS: tuple[OpRow, ...] = tuple(row for row in SEARCH_ROWS if row.model)
