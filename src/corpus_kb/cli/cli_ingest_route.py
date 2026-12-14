"""The routed ingest flows (F3a): the CLI sends, the server runs.

When the seam helper finds a live same-store server (``socket_client``
``resolve_route``), the ingest front doors hand over here instead of
opening the single-writer store a second time. One ``ingest_file`` /
``ingest_text`` socket request per document — the SAME arms the socket
surface serves — so the envelopes match the in-process path.

Paths go ABSOLUTE (the server resolves them in its own working
directory). After the first request is sent there is NO fall back to the
in-process path: a second attempt could run a write twice. Typed
failures print the taxonomy's own message, Fix line, and exit code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from corpus_kb.cli._plumbing import EXIT_FAILED, EXIT_OK, ValidateMode, validate_kwargs
from corpus_kb.cli.cli_ingest import (
    INGEST_EXIT_CONFIG,
    _ingest_exit_code,
    _resolve_files,
    _unsupported_files,
)
from corpus_kb.cli.cli_ingest_views import print_ingest_result
from corpus_kb.errors import CorpusError

if TYPE_CHECKING:
    from corpus_kb.socket_client import RouteTarget

#: The routed ingest runs the whole pipeline server-side; the budget is
#: generous for the same reason the in-process path has none. A hung
#: server answers a typed timeout naming the endpoint when it expires.
INGEST_ROUTE_TIMEOUT_S = 900.0


def _validate_param(validate: ValidateMode | None) -> dict[str, object]:
    """The optional ``validate`` request member, only when the flag came."""
    value = validate_kwargs(validate).get("validate")
    return {"validate": value} if value is not None else {}


def _refused(exc: CorpusError) -> int:
    """Print one typed refusal or failure the taxonomy's way."""
    print(f"ERROR: {exc}")
    print(f"Fix: {exc.remediation}")
    return exc.cli_exit


def text_result_exit(result: dict[str, object], json_output: bool) -> int:
    """The text op's exit for one pipeline envelope — BOTH paths share it.

    The unrouted ``ingest-text`` flow and the routed flow call this, so
    the exit codes cannot drift: 0 ingested, 1 failed (the text command's
    documented table; degraded ``partial`` embeddings are a failure, not
    the files command's 2).
    """
    if json_output:
        # The EXACT pipeline envelope — no reshaping, no added keys.
        print(json.dumps(result, indent=2, default=str))
        return EXIT_OK if result.get("status") == "success" else EXIT_FAILED
    status = str(result.get("status", "error"))
    if status != "success":
        print(f"ingest-text: {status}")
        return EXIT_FAILED
    profile = result.get("profile")
    profile_note = f", profile {profile}" if profile is not None else ""
    print(
        f"ingested {result.get('document_id')}: {result.get('chunk_count')} chunks, "
        f"{result.get('entity_count')} entities{profile_note}"
    )
    return EXIT_OK


async def ingest_files_routed(
    route: RouteTarget,
    path: Path,
    source_type: str | None,
    json_output: bool,
    validate: ValidateMode | None,
    scope: str | None = None,
) -> int:
    """The routed ``ingest`` flow: one ``ingest_file`` request per file."""
    from corpus_kb.socket_client import send_request

    files = _resolve_files(path)
    skipped = _unsupported_files(path)
    if not files and not path.exists():
        print(f"ERROR: path not found: {path}")
        return INGEST_EXIT_CONFIG
    if not files:
        print(f"ERROR: no supported files under {path}")
        return INGEST_EXIT_CONFIG
    results: list[dict[str, object]] = []
    try:
        for file in files:
            params: dict[str, object] = {"file_path": str(file.resolve())}
            if source_type is not None:
                params["source_type"] = source_type
            if scope is not None:
                params["scope"] = scope
            params.update(_validate_param(validate))
            result = await send_request(
                route, "ingest_file", params, timeout_s=INGEST_ROUTE_TIMEOUT_S, token=route.token
            )
            results.append(result)
            if not json_output:
                print_ingest_result(result)
        if not json_output:
            for file in skipped:
                print(f"skipped: {file} (unsupported extension)")
    except CorpusError as exc:
        return _refused(exc)
    if json_output:
        names = [f"{file} (unsupported extension)" for file in skipped]
        print(json.dumps({"results": results, "skipped": names}, indent=2, default=str))
    return _ingest_exit_code(results)


async def ingest_text_routed(
    route: RouteTarget,
    text: str,
    source: str,
    source_type: str,
    json_output: bool,
    validate: ValidateMode | None,
) -> int:
    """The routed ``ingest-text`` flow: one ``ingest_text`` request.

    The envelope exits come from :func:`text_result_exit` — the SAME
    mapping the unrouted command uses, so the exit codes cannot drift
    with a server live.
    """
    from corpus_kb.socket_client import send_request

    params: dict[str, object] = {"text": text, "source": source, "source_type": source_type}
    params.update(_validate_param(validate))
    try:
        result = await send_request(
            route, "ingest_text", params, timeout_s=INGEST_ROUTE_TIMEOUT_S, token=route.token
        )
    except CorpusError as exc:
        return _refused(exc)
    return text_result_exit(result, json_output)
