"""The ``corpus-kb start`` command (SYNC-06 split out of cli/__init__).

The module owns the server transport default (``server.transport``,
#748): a bare ``corpus-kb start`` reads the config value; an explicit
``--transport`` flag always wins.
"""

from __future__ import annotations

from typing import Any

import typer

from corpus_kb.errors import ConfigError

#: The transports the server can run (the argparse choices, typed once).
KNOWN_TRANSPORTS = ("stdio", "http", "sse")

#: The dotted config path the bare-start default reads.
_SERVER_TRANSPORT_KEY = "server.transport"


def resolve_transport(flag: str | None, config: dict[str, Any]) -> str:
    """The transport to run: the flag wins, then ``server.transport``, then http.

    ``server.transport`` (SYNC-06 #748) is the default for a bare
    ``corpus-kb start``; an explicit ``--transport`` flag always wins.
    An unsupported config value raises ``ConfigError``.
    """
    if flag is not None:
        return flag
    server = config.get("server")
    value = server.get("transport") if isinstance(server, dict) else None
    if isinstance(value, str) and value:
        if value not in KNOWN_TRANSPORTS:
            raise ConfigError(
                f"{_SERVER_TRANSPORT_KEY} {value!r} is not supported."
                " Use stdio, http, or sse, or remove the key."
            )
        return value
    return "http"


def start(
    transport: str | None = typer.Option(
        None,
        "--transport",
        help="Server transport (default: server.transport config, then http)",
    ),
    port: int = typer.Option(8010, "--port", help="HTTP server port"),
    host: str | None = typer.Option(
        None,
        "--host",
        help="HTTP bind host (default: server.host config, then localhost)",
    ),
    ui: bool | None = typer.Option(
        None,
        "--ui/--no-ui",
        help="Serve the browser UI (default: follow the ui.enabled config key)",
    ),
) -> int:
    """Start the Corpus-KB server."""
    from corpus_kb.server_wiring import main as server_main

    argv = ["--transport", transport, "--port", str(port)]
    if transport is None:
        # SYNC-06 #748: an unset flag reads the server.transport config
        # default; server_wiring keeps its http argparse default.
        from corpus_kb.config import load_config

        argv = ["--transport", resolve_transport(None, load_config()), "--port", str(port)]
    if host is not None:
        argv.extend(["--host", host])
    if ui is True:
        argv.append("--ui")
    elif ui is False:
        argv.append("--no-ui")
    server_main(argv)
    return 0


def register(app: typer.Typer) -> None:
    """Attach the start command to the main Typer app."""
    app.command("start")(start)
