"""The manifest plane's own tests (latency pass Wave 3).

The four-surface parity lives in the deep catalogue tests and the
surface-parity legs; these tests pin the manifest machinery itself: the
import-time catalogue validation, the derived HTTP entries matching the
catalogue paths, the socket arm set, and the surface-name lockstep.
"""

from __future__ import annotations

import pytest

from corpus_kb.contracts.model import HTTP, MCP, SOCKET, Operation, surfaces_of
from corpus_kb.manifest import (
    SEARCH_ROWS,
    SEARCH_SOCKET_ARMS,
    search_http_routes,
)
from corpus_kb.manifest.model import OpRow, ParamRow
from corpus_kb.manifest.search_rows import DOMAIN_ROWS


def _catalogue(op_name: str) -> Operation:
    from corpus_kb.contracts import OPERATIONS

    return next(op for op in OPERATIONS if op.name == op_name)


def test_rows_cover_exactly_the_search_family() -> None:
    """Seven rows, one per catalogue search op, no stragglers."""
    from corpus_kb.contracts import OPERATIONS

    catalogue_search = {op.name for op in OPERATIONS if op.family == "search"}
    assert {row.op for row in SEARCH_ROWS} == catalogue_search
    assert len(SEARCH_ROWS) == 7


def test_http_entries_match_catalogue_paths_and_methods() -> None:
    """Every derived route path + method equals its catalogue HTTP spec."""
    entries = {path: (fn, methods) for path, fn, methods in search_http_routes()}
    assert len(entries) == 7
    for row in SEARCH_ROWS:
        spec = surfaces_of(_catalogue(row.op), HTTP)[0]
        assert spec.route in entries
        fn, methods = entries[spec.route]
        assert methods == [spec.method]
        assert callable(fn)


def test_socket_arms_are_the_domain_ops_without_spec_rows() -> None:
    """Derived arms = the domain rows minus the ops whose socket surface
    already rides the mechanical spec rows (search_context and friends)."""
    domain_names = {row.op for row in DOMAIN_ROWS}
    assert domain_names == {"search", "search_context", "query", "verify_answer"}
    assert set(SEARCH_SOCKET_ARMS) == {"search", "query", "verify_answer"}


def test_mcp_names_ride_the_catalogue_unchanged() -> None:
    """The MCP surface derives from the catalogue; rows must not rename it."""
    for row in SEARCH_ROWS:
        spec = surfaces_of(_catalogue(row.op), MCP)[0]
        assert spec.route == row.op


def test_socket_methods_match_the_catalogue() -> None:
    """The derived arms' dispatch names equal the catalogue socket methods."""
    for op_name in SEARCH_SOCKET_ARMS:
        spec = surfaces_of(_catalogue(op_name), SOCKET)[0]
        assert spec.route == op_name


def test_unknown_catalogue_op_fails_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A row naming an op outside the catalogue fails the import guard."""
    from corpus_kb import manifest

    rogue = OpRow(op="not_an_op", params=(ParamRow("x"),))
    monkeypatch.setattr(manifest, "SEARCH_ROWS", (rogue,))
    with pytest.raises(ValueError, match="no catalogue operation"):
        manifest._validate_rows()


def test_unknown_param_fails_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A row parameter outside its catalogue op fails the import guard."""
    from corpus_kb import manifest

    rogue = OpRow(op="search", params=(ParamRow("not_a_param"),))
    monkeypatch.setattr(manifest, "SEARCH_ROWS", (rogue,))
    with pytest.raises(ValueError, match="outside the catalogue"):
        manifest._validate_rows()


def test_every_cli_param_carries_help_and_the_rows_align_with_catalogue() -> None:
    """Row params are a subset of catalogue params (validated), and every
    CLI-facing param carries its help text (the generated command face)."""
    for row in SEARCH_ROWS:
        for param in row.params:
            if param.cli_style is not None:
                assert param.cli_help, f"{row.op}.{param.name} has no CLI help"
