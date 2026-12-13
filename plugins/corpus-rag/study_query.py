"""Study query commands: ingest, search, similar, ask, sql, events.

Each command picks the study (4-step selection), turns its server up, and
sends one op through the op runner (issue #351); one helper holds the
shared failure lines. ``sql`` posts to the read-only route and passes the
engine's refusal through as one clear message.

Stdlib only.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import op_client
import op_runner
import post_search
import study_commands
import study_server
from engine_paths import plugin_data_dir


def _record_since_status(envelope: dict) -> None:
    """Accumulate ingested/failed counts until the next status prints them.

    One document is one unit: a partial ingest counts as ingested, only
    a hard error counts as failed, and the stage-error list adds nothing.
    """
    path = plugin_data_dir() / "since_status.json"
    counts = {"ingested": 0, "failed": 0}
    if path.is_file():
        with contextlib.suppress(OSError, ValueError):
            counts.update(json.loads(path.read_text(encoding="utf-8")))
    results = envelope.get("results")
    if isinstance(results, list) and results:
        counts["ingested"] += sum(
            1
            for row in results
            if isinstance(row, dict) and row.get("status") in ("success", "partial")
        )
        counts["failed"] += sum(
            1 for row in results if isinstance(row, dict) and row.get("status") == "error"
        )
    elif envelope.get("status") == "success":
        try:
            counts["ingested"] += int(envelope.get("total_documents") or 1)
        except (TypeError, ValueError):
            counts["ingested"] += 1
    elif envelope.get("status") == "partial":
        counts["ingested"] += 1
    else:
        counts["failed"] += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(counts), encoding="utf-8")


def _op_envelope(
    cli: str,
    name: str,
    pairs: list[str],
    base_url: str,
    project_id: str | None = None,
    slug: str | None = None,
) -> tuple[int | None, dict]:
    """Run one op; on failure print one honest line and return its exit code.

    Every query command repeated the same two except arms; one place now.
    """
    try:
        return None, op_runner.run_op(
            cli, name, pairs, base_url, project_id=project_id, slug=slug
        )
    except op_runner.OpError as exc:
        print(f"not ok: {exc}")
        return 2, {}
    except op_client.HttpError as exc:
        print(f"not ok: {exc}")
        return 1, {}


def cmd_ingest(args) -> int:
    cli, slug, study = study_commands.scoped_study(args.study_slug)
    path = str(Path(args.path).expanduser())
    target = Path(path)
    if target.is_dir():
        name, pairs = "ingest_directory", [f"directory_path={path}"]
    elif target.is_file():
        name, pairs = "ingest_file", [f"file_path={path}"]
    else:
        print(f"not ok: no file or folder at {path}")
        return 1
    code, envelope = _op_envelope(
        cli,
        name,
        pairs,
        study_server.base_url(study),
        study.get("project_id"),
        study.get("slug"),
    )
    if code is not None:
        return code
    _record_since_status(envelope)
    status = envelope.get("status")
    if status == "partial":
        # Not a failure: the chunks stored. The vector claim names no
        # missing vectors unless the envelope itself shows them.
        chunks = envelope.get("chunk_count")
        if _vectors_missing(envelope):
            print(
                f"ok: ingested {Path(path).name} with gaps (chunks: {chunks}). "
                "Some chunks have no vector."
            )
        else:
            print(f"ok: ingested {Path(path).name} with gaps (chunks: {chunks}).")
    elif status == "success":
        if "files_processed" in envelope:
            # The walk envelope carries totals, not per-file counts.
            skipped = envelope.get("skipped")
            skip = len(skipped) if isinstance(skipped, list) else 0
            print(
                f"ok: ingested {Path(path).name} into '{slug}' "
                f"(files: {envelope.get('files_processed')}, "
                f"documents: {envelope.get('total_documents')}, "
                f"entities: {envelope.get('total_entities')}, skipped: {skip})."
            )
        else:
            chunks = envelope.get("chunk_count")
            entities = envelope.get("entity_count")
            print(
                f"ok: ingested {Path(path).name} into '{slug}' "
                f"(chunks: {chunks}, entities: {entities})."
            )
    else:
        print(f"not ok: ingest into '{slug}' failed.")
        print(json.dumps(envelope, indent=2, default=str)[:2000])
    # The degraded notice sits outside the success branch on purpose: it
    # fires whenever the envelope says `degraded`, whatever the status is.
    if envelope.get("degraded"):
        print("Some chunks have no vector (degraded). Run `corpus-rag reembed`.")
    return 0 if status in ("success", "partial") else 1


def _vectors_missing(envelope: dict) -> bool:
    """True when the ingest envelope shows chunks without a stored vector.

    The degrade flag decides when set; else stored vectors are compared
    with the stored chunk total. With no signal there is no claim.
    """
    if envelope.get("degraded"):
        return True
    total = envelope.get("pg_chunk_total")
    vectors = envelope.get("pg_vector_count")
    return isinstance(total, int) and isinstance(vectors, int) and vectors < total


def _print_hits(envelope: dict) -> int:
    if envelope.get("status") == "unavailable":
        # The op abstained (design G1): reason and remedy, not "No matches.".
        print(f"not available: {envelope.get('reason', 'unknown')}")
        remedy = envelope.get("remedy")
        if remedy:
            print(f"  remedy: {remedy}")
        return 0
    hits = envelope.get("result")
    if not isinstance(hits, list) or not hits:
        print("No matches.")
        _print_degraded_note(envelope.get("degraded_excluded"))
        return 0
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        score = hit.get("score", "?")
        source = hit.get("source") or hit.get("document") or hit.get("doc_id") or "?"
        print(f"[{score}] {source}  chunk {hit.get('chunk_id', '?')}")
        snippet = str(hit.get("snippet") or hit.get("text") or "").strip()
        print(f"    {' '.join(snippet.split())[:240]}")
    _print_degraded_note(envelope.get("degraded_excluded"))
    return 0


def _print_degraded_note(excluded: object) -> None:
    """One honest line from ``degraded_excluded``; silent when clean.

    The producer always emits ``{"count": 0, "reasons": []}``, so the
    dict alone is truthy on healthy searches too. The note fires on a
    count (chunks left out) or on reasons (a vector-arm impairment).
    """
    count = post_search.degraded_count(excluded)
    reasons = post_search.degraded_reasons(excluded)
    if count > 0:
        print(f"Degraded (no-vector) chunks excluded: {count}")
    elif reasons:
        print(f"Search ran degraded ({', '.join(reasons)}); nothing was left out.")


def cmd_search(args) -> int:
    cli, slug, study = study_commands.scoped_study(args.study_slug)
    if args.mode == "context":
        name = "search_context"
        pairs = [
            f"query={args.query}",
            f"k={args.k}",
            f"context_chunks={args.context_chunks}",
        ]
    else:
        name = "search"
        pairs = [f"query={args.query}", f"k={args.k}"]
    code, envelope = _op_envelope(
        cli,
        name,
        pairs,
        study_server.base_url(study),
        study.get("project_id"),
        study.get("slug"),
    )
    if code is not None:
        return code
    print(f"Search '{slug}':")
    code = _print_hits(envelope)
    # The generic post_search extension point (issue #355): registered
    # commands may print more, like derived insights. Fail-open and quiet
    # when nothing is registered or the study is not theirs. The search
    # envelope's degraded_excluded rides along so the degraded signal
    # passes through this point when the count is above zero.
    post_search.run_registered(slug, args.query, excluded=envelope.get("degraded_excluded"))
    return code


def cmd_similar(args) -> int:
    cli, slug, study = study_commands.scoped_study(args.study_slug)
    pairs = [f"chunk_id={args.chunk_id}", f"k={args.k}"]
    code, envelope = _op_envelope(
        cli,
        "search_similar",
        pairs,
        study_server.base_url(study),
        study.get("project_id"),
        study.get("slug"),
    )
    if code is not None:
        return code
    print(f"Chunks similar to {args.chunk_id} in '{slug}':")
    return _print_hits(envelope)


def cmd_ask(args) -> int:
    cli, _slug, study = study_commands.scoped_study(args.study_slug)
    code, envelope = _op_envelope(
        cli,
        "ask",
        [f"query={args.question}"],
        study_server.base_url(study),
        study.get("project_id"),
        study.get("slug"),
    )
    if code is not None:
        return code
    result = envelope.get("result")
    answer = result.get("answer") if isinstance(result, dict) else None
    if answer:
        print(str(answer))
    else:
        print(json.dumps(envelope, indent=2, default=str)[:2000])
    if post_search.degraded_count(envelope.get("degraded_excluded")) > 0:
        print("Some sources were skipped for missing vectors.")
    return 0


def cmd_sql(args) -> int:
    _cli, _slug, study = study_commands.scoped_study(args.study_slug)
    url = study_server.base_url(study) + "/api/query/sql"
    try:
        envelope = op_client.post_json(url, {"sql": args.query}, timeout=300)
    except op_client.HttpError as exc:
        # The engine's read-only guard refuses writes; pass it through.
        print(f"not ok: {exc}")
        return 1
    rows = envelope.get("result", envelope)
    print(json.dumps(rows, indent=2, default=str))
    return 0


def cmd_events(args) -> int:
    cli, slug, study = study_commands.scoped_study(args.study_slug)
    code, envelope = _op_envelope(cli, "events_summary", [], study_server.base_url(study))
    if code is not None:
        return code
    print(f"Event-store health for '{slug}':")
    print(json.dumps(envelope.get("result", envelope), indent=2, default=str))
    return 0
