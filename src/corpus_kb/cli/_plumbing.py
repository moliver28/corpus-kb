"""Shared plumbing for the catalogue-op CLI command modules.

``flow`` and ``exit_for``, the exit-code constants, and the shared option
singletons were copied module to module (Living Corpus W2-W5, AMR wave 2);
they live here once. The config and pool seam stays
``corpus_kb.cli.cli_ingest`` (the owning module): tests patch
``_load_config`` and ``_open_pool`` there, one canonical seam.
"""

from __future__ import annotations

import enum
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypedDict

import typer

from corpus_kb.contracts.model import DEFAULT_TENANT_ID
from corpus_kb.telemetry import emit as emit_event
from corpus_kb.telemetry.attribution import method_id_for_op

if TYPE_CHECKING:
    from corpus_kb.errors import CorpusError

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 3

# Honest no-op statuses: the command answered, there is nothing to fix.
_OK_STATUSES = ("success", "disabled", "empty", "insufficient_data")

_JSON_OPT = typer.Option(False, "--json", help="Machine-readable JSON output")
_TENANT_OPT = typer.Option(DEFAULT_TENANT_ID, "--tenant-id", help="Tenant id")

# The ingest validation gate — the same values the MCP, HTTP, and socket
# surfaces accept on the ingest operations (tools.ingest_common).
_VALIDATE_OPT = typer.Option(
    None,
    "--validate",
    help="Validation gate for this run. Omit it to use the active profile value.",
)

# The research path has no profile lookup: its handler default is off.
_RESEARCH_VALIDATE_OPT = typer.Option(
    None,
    "--validate",
    help="Validation gate for this run. Omit it to use the handler default (off).",
)


class ValidateMode(enum.StrEnum):
    """The four documented caller modes the CLI exposes for ``--validate``.

    Other surfaces pass raw strings; ``resolve_mode`` also accepts the
    read-only ``transcript_meta`` and ``self_retrieval`` modes there. The
    CLI offers only these four (docs/research/HARNESS-PLAYBOOKS.md).
    """

    OFF = "off"
    ADVISORY = "advisory"
    ENFORCE = "enforce"
    CALIBRATE = "calibrate"


class _ValidateKwarg(TypedDict, total=False):
    """The one handler keyword ``--validate`` may add."""

    validate: str


def validate_kwargs(validate: ValidateMode | None) -> _ValidateKwarg:
    """The ``validate`` handler keyword, or nothing when the flag is omitted.

    Omission keeps the surface default: the main pipeline uses the active
    profile's ``validate`` value; the research path uses ``off``.
    """
    return {} if validate is None else {"validate": validate.value}


def exit_for(result: dict[str, object], ok_statuses: tuple[str, ...] = _OK_STATUSES) -> int:
    """Map one op envelope to the honest exit code."""
    status = str(result.get("status", "error"))
    if status in ok_statuses:
        return EXIT_OK
    if status == "unavailable":
        return EXIT_CONFIG
    return EXIT_FAILED


def _report_failure(exc: CorpusError) -> int:
    """Print one typed failure the taxonomy's way and return its exit code."""
    print(f"ERROR: {exc}")
    print(f"Fix: {exc.remediation}")
    return exc.cli_exit


async def flow(
    module_name: str,
    op_name: str,
    kwargs: dict[str, Any],
    json_output: bool,
    emit: Callable[[dict[str, object], bool], None],
    ok_statuses: tuple[str, ...] = _OK_STATUSES,
) -> int:
    """One command flow: load config, open the pool, call, emit, map.

    The caller owns ``emit`` (each op prints its own summary lines); this
    function owns the pool lifecycle and the error mapping. The pool
    closes on every path (success, typed error, unexpected raise).

    F3b routing: a live same-store server (F3a ``resolve_route``) becomes
    THE runtime — the op goes over the socket through the catalogue's own
    socket method, the SAME arm the socket surface serves, so the
    envelope (and this flow's emit and exit mapping) is unchanged, and no
    second single-writer open happens. With no server the path is today's
    in-process one, byte-identical. A routed call skips the local
    telemetry emit: register ops land their event server-side through
    their spec arms; the search and ingest_text hand arms are declared
    no-event paths, so a routed MCP run writes no event for those two.
    """
    from corpus_kb.cli import cli_ingest
    from corpus_kb.errors import CorpusError

    module = __import__(f"corpus_kb.tools.{module_name}", fromlist=[op_name])
    handler: Callable[..., Awaitable[dict[str, object]]] = getattr(module, op_name)
    cfg = cli_ingest._load_config()

    try:
        routed: dict[str, object] | None = await _routed_result(cfg, op_name, kwargs)
    except CorpusError as exc:
        # A routed failure is a server-side failure: the taxonomy's
        # message, Fix line, and class exit survive the socket (the same
        # contract the routed ingest front doors use).
        return _report_failure(exc)
    if routed is not None:
        emit(routed, json_output)
        return exit_for(routed, ok_statuses)

    pool = await cli_ingest._open_pool(cfg)

    # Opt-in telemetry (issue #442): one event per register-op run when
    # telemetry.enabled is on; method_id None (non-register ops) writes
    # nothing. The envelope and the error path stay untouched.
    async def call() -> dict[str, object]:
        return await handler(pool, cfg, **kwargs)

    try:
        result = await emit_event(call, method_id=method_id_for_op(op_name, kwargs), config=cfg)
    except CorpusError as exc:
        # One failure class keeps one exit code and one printed pair on
        # both the routed and the in-process paths.
        return _report_failure(exc)
    finally:
        await pool.close()
    emit(result, json_output)
    return exit_for(result, ok_statuses)


async def _routed_result(
    cfg: dict[str, Any], op_name: str, kwargs: dict[str, Any]
) -> dict[str, object] | None:
    """The live same-store server's envelope for one op, or None.

    ``None`` when no server serves this store (or the op has no socket
    method): the caller takes today's in-process path unchanged. After a
    request is SENT there is no fall back — the envelope or a typed
    error comes back, never a second attempt.
    """
    from corpus_kb.contracts import socket_method_for_op
    from corpus_kb.socket_client import ROUTE_REQUEST_TIMEOUT_S, resolve_route, send_request

    route = await resolve_route(cfg)
    if route is None:
        return None
    method = socket_method_for_op(op_name)
    if method is None:
        return None
    return await send_request(
        route, method, dict(kwargs), timeout_s=ROUTE_REQUEST_TIMEOUT_S, token=route.token
    )
