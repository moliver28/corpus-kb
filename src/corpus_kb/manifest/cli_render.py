"""Manifest CLI renderers and exit maps (Wave 3, verbatim moves).

The five result renderers and three exit-code maps move byte-identical
from the replaced hand modules (``cli_search``, ``cli_query``,
``cli_lexical_reads``): same printed lines, same order, same exit
codes. The manifest rows (``search_rows``) name the renderer, label,
and exit map per operation; ``cli_commands`` calls them.

Exit codes mirror ``cli._plumbing`` (EXIT_OK 0, EXIT_FAILED 1,
EXIT_CONFIG 3) as literals — importing the CLI package here would drag
the whole command table into this lean package's cold import.
"""

from __future__ import annotations

import json

_EXIT_OK = 0
_EXIT_FAILED = 1
_EXIT_CONFIG = 3

_SNIPPET_LIMIT = 160
_TRUNCATED = "..."


def exit_for(result: dict[str, object], exit_map: str) -> int:
    """Map one envelope to its honest exit code (three map kinds)."""
    status = str(result.get("status", "error"))
    if exit_map == "success_only":
        return _EXIT_OK if status == "success" else _EXIT_FAILED
    if status == "unavailable":
        return _EXIT_CONFIG
    if exit_map == "lexical":
        return _EXIT_OK if status == "success" else _EXIT_FAILED
    return _EXIT_OK if status in ("success", "degraded_empty") else _EXIT_FAILED


def _hits(result: dict[str, object]) -> list[dict[str, object]]:
    raw = result.get("result", [])
    if not isinstance(raw, list):
        return []
    return [hit for hit in raw if isinstance(hit, dict)]


def _snippet(text: str) -> str:
    """One flattened line of at most 160 characters."""
    flat = " ".join(text.split())
    if len(flat) <= _SNIPPET_LIMIT:
        return flat
    cut = _SNIPPET_LIMIT - len(_TRUNCATED)
    return flat[:cut].rstrip() + _TRUNCATED


def _hit_label(hit: dict[str, object]) -> str:
    """The document's readable name: its source, else its file path."""
    for key in ("source", "file_path"):
        value = hit.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _print_hit(rank: int, hit: dict[str, object]) -> None:
    """One hit line: score, the document name beside its id, the snippet."""
    score = hit.get("score")
    doc_id = hit.get("doc_id")
    label = _hit_label(hit)
    head = f"{label} ({doc_id})" if label else str(doc_id)
    print(f"{rank}. [{score}] {head} :: {_snippet(str(hit.get('text', '')))}")


def _json_envelope(result: dict[str, object]) -> None:
    """The EXACT handler envelope — no reshaping, no added keys."""
    print(json.dumps(result, indent=2, default=str))


def render(row_label: str, result: dict[str, object], renderer: str, json_output: bool) -> None:
    """Print one envelope through its row's renderer."""
    if renderer == "query":
        _render_query(result, json_output)
    elif renderer == "verify":
        _render_verify(result, json_output)
    elif renderer == "lexical":
        _render_lexical(result, json_output)
    elif renderer == "search":
        _render_search(result, json_output)
    else:
        _render_rows(row_label, result, json_output)


def _render_search(result: dict[str, object], json_output: bool) -> None:
    """The ``search`` face (label ``search``, remedy on degraded empty)."""
    if json_output:
        _json_envelope(result)
        return
    status = str(result.get("status", "error"))
    if status not in ("success", "degraded_empty"):
        print(f"search: {status}")
        return
    hits = _hits(result)
    for rank, hit in enumerate(hits, start=1):
        _print_hit(rank, hit)
    if not hits:
        print("no results")
    if status == "degraded_empty":
        print(f"search: {status}")
        remedy = result.get("remedy")
        if remedy:
            print(f"  remedy: {remedy}")


def _render_rows(label: str, result: dict[str, object], json_output: bool) -> None:
    """The ranked-rows face (search-similar / search-context)."""
    if json_output:
        _json_envelope(result)
        return
    status = str(result.get("status", "error"))
    if status not in ("success", "degraded_empty"):
        print(f"{label}: {status}")
        reason = result.get("reason")
        if reason:
            print(f"  reason: {reason}")
        remedy = result.get("remedy")
        if reason and remedy:
            print(f"  remedy: {remedy}")
        return
    hits = _hits(result)
    for rank, hit in enumerate(hits, start=1):
        _print_hit(rank, hit)
    if not hits:
        print("no results")
    if status == "degraded_empty":
        remedy = result.get("remedy")
        tail = f"  remedy: {remedy}" if remedy else ""
        print(f"{label}: {status}{tail}")


def _render_lexical(result: dict[str, object], json_output: bool) -> None:
    """The vector-free lexical face (lexical-similar / lexical-duplicates)."""
    if json_output:
        _json_envelope(result)
        return
    status = str(result.get("status", "error"))
    if status == "unavailable":
        print(f"lexical: {status}")
        reason = result.get("reason")
        if reason:
            print(f"  reason: {reason}")
        remedy = result.get("remedy")
        if reason and remedy:
            print(f"  remedy: {remedy}")
        return
    rows = result.get("result")
    rows = rows if isinstance(rows, list) else []
    hits = [row for row in rows if isinstance(row, dict)]
    for rank, row in enumerate(hits, start=1):
        source = row.get("source") or row.get("chunk_id", "?")
        print(f"{rank}. [{row.get('score', '?')}] {source}  chunk {row.get('chunk_id', '?')}")
    if not hits:
        print("no results")
    if result.get("window_truncated"):
        from corpus_kb.tools.lexical_similar_tools import MAX_CHUNK_WINDOW

        print(f"Note: the corpus filled the chunk window ({MAX_CHUNK_WINDOW} chunks).")
        print("The ranking covered a prefix only; results are partial.")


def _render_query(result: dict[str, object], json_output: bool) -> None:
    """The routed-query face (decision line, then generic rows)."""
    if json_output:
        _json_envelope(result)
        return
    if result.get("status") != "success":
        print(f"query: {result.get('status', 'error')}")
        return
    payload = result.get("result")
    body = payload if isinstance(payload, dict) else {}
    # The routed envelope: {"decision": {"route", "confidence", "fallback"},
    # "results": [backend-shaped rows]} — SQL rows are stat dicts, vector
    # rows carry text. Render the decision first, then rows generically.
    decision = body.get("decision")
    route = decision.get("route", "unknown") if isinstance(decision, dict) else "unknown"
    confidence = decision.get("confidence") if isinstance(decision, dict) else None
    suffix = f" (confidence {confidence:.2f})" if isinstance(confidence, (int, float)) else ""
    print(f"route: {route}{suffix}")
    hits = body.get("results")
    rows = [row for row in hits if isinstance(row, dict)] if isinstance(hits, list) else []
    for rank, row in enumerate(rows, start=1):
        text = " ".join(str(row.get("text", "")).split())
        if text:
            print(f"{rank}. {row.get('doc_id', '?')} :: {text[:160]}")
        else:
            flat = ", ".join(f"{key}: {value}" for key, value in list(row.items())[:8])
            print(f"{rank}. {flat[:160]}")
    if not rows:
        print("no results")


def _render_verify(result: dict[str, object], json_output: bool) -> None:
    """The verify-answer face (groundedness line, then verdicts)."""
    if json_output:
        _json_envelope(result)
        return
    if result.get("status") != "success":
        print(f"verify-answer: {result.get('status', 'error')}")
        return
    payload = result.get("result")
    body = payload if isinstance(payload, dict) else {}
    print(f"groundedness: {body.get('groundedness')} abstained: {body.get('abstained')}")
    verdicts = body.get("verdicts")
    rows = [row for row in verdicts if isinstance(row, dict)] if isinstance(verdicts, list) else []
    for rank, row in enumerate(rows, start=1):
        print(f"{rank}. {row.get('verdict', '?'):8s} claim: {row.get('claim', '')[:140]}")
