"""Manifest adapter-row model (latency pass Wave 3, zero-drift rule 2).

The catalogue (``corpus_kb.contracts``) stays the ONE source of truth for
an operation's shape: name, family, handler, params, envelope, surfaces.
This module adds the ADAPTER row: the per-surface facts a catalogue row
does not carry. The surface engines (``cli_commands``, ``http_routes``,
``socket_arms``) derive the search family's commands, routes, and arms
from these rows, so one manifest row drives three surfaces and the MCP
surface (already catalogue-derived) completes the four.

Rows live beside their family in ``search_rows``. Every row is validated
against the catalogue at import (``validate_rows``), so the manifest can
never name an operation or parameter the catalogue does not declare.

No third-party imports at module level: this package's cold import sits
under the ``bench_manifest_surface_import_p50_ms`` ceiling, enforced by
the ``manifest-import`` gate (poe target + CI job + enforcement-map row).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ParamRow:
    """One operation parameter across the derived surfaces.

    ``binding`` says how the HTTP body / socket params supply the value:
    ``req`` (required key), ``opt`` (optional key), ``getdef`` (``get``
    with the row's literal default), ``tenant`` (the tenant UUID, the
    shared catalogue default on HTTP). ``coerce`` names the value
    coercion: ``raw`` (pass through), ``int`` (the strict opt_int path),
    ``str_list`` (string list, the ``chunk_ids`` shape).

    The CLI fields carry the typer face; a parameter a surface does not
    take (``search-context`` has no ``--context-chunks``) leaves
    ``cli_style`` unset. ``cli_pos`` marks the parameters the CLI passes
    positionally; the rest ride as keywords.
    """

    name: str
    binding: str = "opt"
    coerce: str = "raw"
    default: object = None
    cli_style: str | None = None  # "arg" | "opt" | "listopt"; None = not on CLI
    cli_pos: bool = False
    cli_help: str = ""
    cli_min: int | None = None
    cli_flag: str | None = None  # override; default "--" + name underscores→hyphens


@dataclass(frozen=True)
class OpRow:
    """One operation's derived-surface adapter row.

    Handler shapes: a ``model`` row builds the domain command and calls
    the named getter/method (the search, query, and verify_answer read
    paths on HTTP and socket). A ``module``/``fn`` row calls the shared
    tool function (the CLI flows for the whole family; the HTTP routes
    for the tool-shaped pair).

    ``wrap`` is the envelope finisher, shared by HTTP and socket:
    ``raw`` (the tool dict as-is), ``payload`` (``envelope_to_payload``),
    ``context`` (the tool layer's ``context_payload``), ``trace`` and
    ``trace_nn`` (``{"status": "success", "result": ...}`` plus the
    shared trace attach; ``_nn`` adds ``exclude_none=True``). ``span``
    names the tracing span constant the trace wraps enter.
    """

    op: str
    params: tuple[ParamRow, ...]
    # Domain-command shape (HTTP route + socket arm).
    model: str | None = None
    handler_get: str | None = None  # "module:getter"
    handler_method: str | None = None
    # Shared tool shape (HTTP tool routes + CLI flows).
    module: str | None = None
    fn: str | None = None
    wrap: str = "raw"
    span: str | None = None
    # CLI face (flow shape + renderer). The flow derives from cli_pool,
    # cli_config, and the module/fn tool face — no extra kind field.
    cli_pool: str = "pos"  # "pos" (first positional) | "kw_pg_pool"
    cli_config: bool = True
    command: str = ""  # the typer command name
    renderer: str = "rows"  # rows | search | lexical | query | verify
    label: str = ""  # the renderer's status-line label
    exit_map: str = "search"  # search | success_only | lexical
