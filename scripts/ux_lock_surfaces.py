"""Surface snapshot builders for the UX contract lock gate (issue #663).

Each builder returns the deterministic snapshot text for one user-visible
surface: CLI help tree, HTTP routes + OpenAPI + error bodies, socket
methods + envelopes, MCP tools, and both config.yaml defaults. The gate
script (scripts/ux_lock.py) compares these texts with the committed set.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from corpus_kb.errors import CorpusError

ROOT = Path(__file__).resolve().parents[1]
ANSI_STRIP = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
HELP_ENV = {"COLUMNS": "100", "LINES": "200", "TERM": "dumb", "NO_COLOR": "1"}


def json_text(payload: object) -> str:
    """Stable JSON text with sorted keys and one trailing newline."""
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _help_text(output: str) -> str:
    """Normalize one help page: no ANSI, no trailing spaces, no blank edges."""
    cleaned = [line.rstrip() for line in ANSI_STRIP.sub("", output).splitlines()]
    return "\n".join(cleaned).strip("\n") + "\n"


def command_paths(command: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Every command path in the Click tree, root first, sorted recursively."""
    paths = [prefix]
    children = getattr(command, "commands", {}) or {}
    for name in sorted(children):
        paths.extend(command_paths(children[name], (*prefix, name)))
    return paths


def _cli_help_snapshot() -> dict[str, str]:
    """Capture the rendered ``--help`` page for every command and option."""
    import typer
    from click.testing import CliRunner

    from corpus_kb.cli import app

    command = typer.main.get_command(app)
    runner = CliRunner()
    sections: list[str] = []
    for path in command_paths(command):
        label = " ".join(("corpus-kb", *path))
        result = runner.invoke(command, [*path, "--help"], prog_name="corpus-kb", env=HELP_ENV)
        if result.exit_code != 0 or result.exception is not None:
            raise RuntimeError(f"help failed for {label}: {result.exception!r}")
        sections.append(f"=== {label} ===\n{_help_text(result.output)}")
    return {"cli_help.txt": "\n".join(sections)}


def _error_instances() -> dict[str, CorpusError]:
    """Every CorpusError subclass instance with one fixed probe message."""
    from corpus_kb import errors as errors_mod

    return {
        name: cls("ux-lock probe")
        for name, cls in sorted(vars(errors_mod).items())
        if inspect.isclass(cls)
        and issubclass(cls, errors_mod.CorpusError)
        and cls is not errors_mod.CorpusError
    }


def _http_snapshot() -> dict[str, str]:
    """HTTP route table, OpenAPI document, and every error body shape."""
    from corpus_kb import errors as errors_mod
    from corpus_kb.api._body import error_response
    from corpus_kb.api.http import create_http_app
    from corpus_kb.contracts import OPERATIONS
    from corpus_kb.contracts.openapi import build_openapi

    routes = sorted(
        (
            {
                "path": getattr(route, "path", ""),
                "methods": sorted(getattr(route, "methods", None) or []),
                "name": getattr(route, "name", ""),
            }
            for route in create_http_app().routes
        ),
        key=lambda row: (row["path"], row["methods"], row["name"]),
    )
    openapi = build_openapi(OPERATIONS)
    # A release version bump is not a UX change; pin a placeholder.
    openapi["info"]["version"] = "<package-version>"
    error_bodies: dict[str, object] = {}
    for error_type in sorted(errors_mod.ERROR_MAP):
        response = error_response(error_type, "ux-lock probe")
        error_bodies[error_type] = {
            "http_status": response.status_code,
            "body": json.loads(response.body),
        }
    typed_bodies: dict[str, object] = {}
    for name, exc in _error_instances().items():
        response = error_response(exc)
        typed_bodies[name] = {
            "error_type": exc.error_type,
            "http_status": response.status_code,
            "body": json.loads(response.body),
        }
    payload = {
        "routes": routes,
        "openapi": openapi,
        "error_bodies": error_bodies,
        "typed_error_bodies": typed_bodies,
    }
    return {"http.json": json_text(payload)}


def _socket_snapshot() -> dict[str, str]:
    """Socket method table, wire frames, and the catalogue envelope inventory."""
    from corpus_kb.api.socket_ops import arms
    from corpus_kb.cli.cli_operations import build_inventory
    from corpus_kb.socket_frames import (
        IDENTITY_REFUSAL,
        TOKEN_REFUSAL,
        error_frame,
        overrun_error_frame,
        typed_error_frame,
    )
    from corpus_kb.socket_identity import IDENTITY_METHOD

    frames: dict[str, object] = {}
    for name, exc in _error_instances().items():
        frames[name] = typed_error_frame(exc, "ux-lock")
    payload = {
        "methods": sorted(arms()),
        "identity_method": IDENTITY_METHOD,
        "typed_error_frames": frames,
        "protocol_frames": {
            "method_not_found": error_frame(-32601, "Method not found", "ux-lock"),
            "token_refusal": typed_error_frame(TOKEN_REFUSAL, "ux-lock"),
            "identity_refusal": typed_error_frame(IDENTITY_REFUSAL, "ux-lock"),
            "overrun": overrun_error_frame(),
        },
        "operations": build_inventory(),
    }
    return {"socket.json": json_text(payload)}


def _mcp_snapshot() -> dict[str, str]:
    """MCP tool table (names, descriptions, input schemas) and server metadata."""
    import logging

    from corpus_kb.mcp_server import SERVER_INSTRUCTIONS, build_mcp_server
    from corpus_kb.registry.surfaces import SERVER_DESCRIPTION, SERVER_NAME

    async def list_tools() -> list[dict[str, object]]:
        server = build_mcp_server(None, None)
        tools = await server.list_tools()
        return sorted(
            (
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                }
                for tool in tools
            ),
            key=lambda row: str(row["name"]),
        )

    logging.getLogger("corpus_kb.mcp_server").setLevel(logging.WARNING)
    payload = {
        "server": {
            "name": SERVER_NAME,
            "description": SERVER_DESCRIPTION,
            "instructions": SERVER_INSTRUCTIONS,
        },
        "tools": asyncio.run(list_tools()),
    }
    return {"mcp.json": json_text(payload)}


def _config_snapshot() -> dict[str, str]:
    """Both config.yaml defaults plus the code-side defaults, leaf-for-leaf."""
    import yaml

    from corpus_kb._setup.config_lockstep import flatten_leaves, packaged_yaml_path
    from corpus_kb.config import get_default_config

    def load(path: Path) -> dict[str, object]:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return flatten_leaves(data if isinstance(data, dict) else {})

    payload = {
        "code_defaults": flatten_leaves(get_default_config()),
        "packaged_config_yaml": load(packaged_yaml_path()),
        "root_config_yaml": load(ROOT / "config.yaml"),
    }
    return {"config.json": json_text(payload)}


def build_snapshots() -> dict[str, str]:
    """Build every Python-side snapshot file text, keyed by file name."""
    snapshots: dict[str, str] = {}
    for builder in (
        _cli_help_snapshot,
        _http_snapshot,
        _socket_snapshot,
        _mcp_snapshot,
        _config_snapshot,
    ):
        snapshots.update(builder())
    return snapshots
