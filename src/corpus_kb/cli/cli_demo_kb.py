"""The ``corpus-kb demo-kb`` front door (UX program Wave 6).

One command loads the bundled general-RAG sample corpus
(``corpus_kb/demo_corpus`` in the installed package, ``docs/demo-kb``
in a clone) through the standard ingest tool layer, so a fresh
database has something to search before any real files arrive.

A lifecycle command in the quickstart/eval family. The ``demo_load``
catalogue row (``contracts/catalogue_demo.py``) owns this operation's
envelope contract; the MCP tool and POST /api/demo/load share it.

HONEST EXIT CODES: ``0`` every sample file ingested or skipped unchanged,
``1`` the corpus is missing or some file failed (the receipt says which).

F3b routing: beside a live same-store server the load goes over the
socket through the ``demo_load`` arm (the SAME handler server-side), so
this command never opens the single-writer store a second time. With no
server the path is today's in-process load, unchanged.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import typer

from corpus_kb.cli._plumbing import EXIT_FAILED, EXIT_OK

if TYPE_CHECKING:
    from corpus_kb.socket_client import RouteTarget


def register(app: typer.Typer) -> None:
    """Attach the demo-kb command to the main Typer app."""
    app.command("demo-kb")(demo_kb)


async def _load_envelope(cfg: dict[str, Any], route: RouteTarget | None) -> dict[str, Any]:
    """The demo receipt: routed through the server, or the in-process load.

    A route set, the receipt comes from the ``demo_load`` arm — the same
    handler this command runs in-process. No route, today's local load.
    After a request is sent there is no fall back.
    """
    from corpus_kb.demo_kb import load_demo_kb
    from corpus_kb.socket_client import ROUTE_REQUEST_TIMEOUT_S, send_request

    if route is not None:
        return await send_request(
            route, "demo_load", {}, timeout_s=ROUTE_REQUEST_TIMEOUT_S, token=route.token
        )
    return await load_demo_kb(cfg)


def _print_receipt(envelope: dict[str, object]) -> None:
    """The human receipt: one line per file, then the totals.

    A degraded load adds two lines: what is missing, and the repair.
    """
    result = envelope.get("result")
    result_dict = result if isinstance(result, dict) else {}
    ingested = result_dict.get("ingested")
    skipped = result_dict.get("skipped")
    chunk_counts = result_dict.get("chunk_counts")
    ingested_list = [str(name) for name in ingested] if isinstance(ingested, list) else []
    skipped_list = [str(name) for name in skipped] if isinstance(skipped, list) else []
    counts = (
        {str(k): int(v) for k, v in chunk_counts.items()} if isinstance(chunk_counts, dict) else {}
    )
    for name in ingested_list:
        print(f"[OK] {name}: {counts.get(name, 0)} chunk(s)")
    for name in skipped_list:
        print(f"[SKIP] {name}: unchanged")
    print(f"ingested {len(ingested_list)}, skipped {len(skipped_list)}")
    if result_dict.get("degraded") is True:
        print("DEGRADED: some chunks have no usable vectors. Text search still works.")
        print("Repair: start Ollama, then run corpus-kb ingest --reembed")


def _failures_line(envelope: dict[str, object]) -> str:
    """One 'name: message' entry per failed file, from result.failures."""
    result = envelope.get("result")
    result_dict = result if isinstance(result, dict) else {}
    failures = result_dict.get("failures")
    if not isinstance(failures, dict):
        return ""
    return "; ".join(f"{name}: {failures[name]}" for name in sorted(failures))


def demo_kb(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Load the sample knowledge corpus into the database.

    Ingests the bundled markdown files (packaged corpus first, clone
    folder second) through the standard pipeline — routed through the
    running server when one serves this store (F3b). Exit codes: 0
    loaded, 1 missing corpus or a failed file.
    """
    from corpus_kb.config import load_config
    from corpus_kb.demo_kb import DemoCorpusMissingError
    from corpus_kb.errors import CorpusError
    from corpus_kb.socket_client import resolve_route

    async def _run() -> dict[str, Any]:
        cfg = load_config()
        return await _load_envelope(cfg, await resolve_route(cfg))

    try:
        envelope = asyncio.run(_run())
    except DemoCorpusMissingError as exc:
        print(f"ERROR: {exc}")
        print(f"Fix: {exc.remediation}")
        raise typer.Exit(code=EXIT_FAILED) from None
    except CorpusError as exc:
        # A routed failure is a server-side failure: the taxonomy's
        # message, Fix line, and class exit survive the socket.
        print(f"ERROR: {exc}")
        print(f"Fix: {exc.remediation}")
        raise typer.Exit(code=exc.cli_exit) from None
    if json_output:
        print(json.dumps(envelope, indent=2))
    else:
        _print_receipt(envelope)
        failures = _failures_line(envelope)
        if failures:
            print(f"PARTIAL: {failures}")
    status = str(envelope.get("status", "error"))
    if status != "success":
        raise typer.Exit(code=EXIT_FAILED)
    return EXIT_OK


__all__ = ["demo_kb", "register"]
