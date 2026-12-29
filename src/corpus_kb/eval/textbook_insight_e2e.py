"""End-to-end textbook evidence: one real book, plan off vs on (task 13).

Each arm ingests the book through ``ingest_file`` into a throwaway
DuckDB file and records status, token usage, and embedding mode.
``evaluate_insight`` scores the stored document; the probe calls the
product's own ``search``. Exit 0 only when every gate passes.
"""

import argparse
import asyncio
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from corpus_kb.eval.textbook_insight_eval import (
    ProbeHit,
    evaluate_insight,
    load_insight_rows,
)

GATE_FLOOR_LINKED = 0.80
GATE_FLOOR_COMPONENT = 0.80
GATE_RETRIEVAL_SLACK = 0.02
#: The on arm may spend ten percent more embed prompt tokens (the header).
EMBED_TOKEN_BUDGET = 1.10
#: Seconds to wait for a started ``ollama serve`` to answer the tags call.
OLLAMA_READY_S = 90.0


def arm_config(
    plan_enabled: bool, db_path: Path, parser: str, ollama_host: str | None = None
) -> dict[str, Any]:
    """One arm's config: the DuckDB file, regex extraction, the page parser."""
    from corpus_kb.config import load_config

    cfg: dict[str, Any] = load_config()
    database = dict(cfg.get("database") or {})
    database["backend"] = "duckdb"
    database["connection_string"] = str(db_path)
    cfg["database"] = database
    textbook = dict(cfg.get("textbook") or {})
    textbook["parser"] = parser
    textbook["plan_enabled"] = plan_enabled
    # Private cache: the user cache must not diverge the scored plan.
    textbook["cache_dir"] = str(db_path.parent)
    cfg["textbook"] = textbook
    extraction = dict(cfg.get("extraction") or {})
    extraction["backend"] = "regex"
    cfg["extraction"] = extraction
    if ollama_host:
        cfg["embedding"] = {**(cfg.get("embedding") or {}), "base_url": ollama_host}
    return cfg


def _tags_url(cfg: dict[str, Any]) -> str:
    embedding = cfg.get("embedding") or {}
    base = str(embedding.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
    return f"{base}/api/tags"


def _tags_up(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=4):
            return True
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def ensure_ollama(cfg: dict[str, Any]) -> str:
    """The tags endpoint, up; start ``ollama serve`` when nothing answers."""
    url = _tags_url(cfg)
    if _tags_up(url):
        return url
    try:
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        print("ollama is down and the ollama command is not on PATH", file=sys.stderr)
        raise SystemExit(2) from None
    deadline = time.monotonic() + OLLAMA_READY_S
    while time.monotonic() < deadline:
        if _tags_up(url):
            return url
        time.sleep(2.0)
    print(f"ollama did not answer {url} in {OLLAMA_READY_S:.0f}s", file=sys.stderr)
    raise SystemExit(2)


def probe_plan(pdf: Path):
    """The probe-target plan, built once: identical probe sets per arm."""
    from corpus_kb.eval.textbook_plan_build import build_plan
    from corpus_kb.eval.textbook_plan_golden_dump import book_page_texts

    opened = book_page_texts(pdf)
    if opened is None:
        return None
    sha, bookmarks, texts = opened
    return build_plan(pdf.stem, sha, texts, bookmarks)


async def run_arm(pdf, work_dir, arm, plan_enabled, parser, ollama_host, targets):
    """One arm: fresh DuckDB file, ingest, then the insight metrics."""
    from corpus_kb._setup.migrate import run_migrations
    from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store
    from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID
    from corpus_kb.tools.ingest_tools import ingest_file
    from corpus_kb.tools.search_tools import search

    cfg = arm_config(plan_enabled, work_dir / f"{arm}.duckdb", parser, ollama_host)
    await run_migrations(config_conn_str(cfg))
    store = await open_pool_typed_store(config_conn_str(cfg))
    try:
        result = await ingest_file(str(pdf), store, cfg)
        tenant = str(result.get("tenant_id") or DEFAULT_TENANT_ID)
        document_id = str(result.get("document_id"))
        rows = await load_insight_rows(store, tenant, document_id)
        by_chunk = {chunk.chunk_id: chunk for chunk in rows.chunks}

        async def probe(query: str, k: int) -> list[ProbeHit]:
            payload = await search(store, query, config=cfg, tenant_id=tenant, k=k)
            return [
                ProbeHit(chunk.chunk_id, chunk.page_start, chunk.page_end, chunk.path_key)
                for chunk in (
                    by_chunk.get(str(row.get("chunk_id"))) for row in payload.get("result") or []
                )
                if chunk is not None
            ]

        metrics = await evaluate_insight(rows, targets, probe)
        return {
            "arm": arm,
            "plan_enabled": plan_enabled,
            "status": result.get("status"),
            "document_id": document_id,
            "embedding_mode": result.get("embedding_mode"),
            "token_usage": result.get("token_usage"),
            "metrics": metrics,
        }
    finally:
        await store.close()


def _prompt_tokens(usage: dict[str, Any] | None) -> int | None:
    embed = (usage or {}).get("embed") or {}
    value = embed.get("prompt_tokens")
    return value if isinstance(value, int) else None


def gate_verdict(
    off_metrics: dict[str, Any],
    on_metrics: dict[str, Any],
    off_tokens: dict[str, Any] | None,
    on_tokens: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """One verdict row per gate, in the plan's order.

    The embed-token gate binds only when the provider reported both totals.
    """
    off_hits = float(off_metrics.get("probe_hit_at_5") or 0.0)
    on_hits = float(on_metrics.get("probe_hit_at_5") or 0.0)
    on_linked = float(on_metrics.get("linked_section_share") or 0.0)
    on_largest = float(on_metrics.get("largest_component_share") or 0.0)
    on_violations = int(on_metrics.get("builds_on_order_violations") or 0)
    on_depends = int(on_metrics.get("depends_on_edges") or 0)
    off_prompt, on_prompt = _prompt_tokens(off_tokens), _prompt_tokens(on_tokens)
    tokens_pass = (
        off_prompt is None or on_prompt is None or on_prompt <= off_prompt * EMBED_TOKEN_BUDGET
    )
    tokens_detail = (
        "not reported"
        if off_prompt is None or on_prompt is None
        else f"prompt_tokens off={off_prompt} on={on_prompt}"
    )
    rows = (
        (
            "retrieval",
            on_hits >= off_hits - GATE_RETRIEVAL_SLACK,
            f"probe_hit_at_5 off={off_hits:.3f} on={on_hits:.3f}",
        ),
        ("linked_sections", on_linked >= GATE_FLOOR_LINKED, f"on={on_linked:.3f} (floor 0.80)"),
        (
            "largest_component",
            on_largest >= GATE_FLOOR_COMPONENT,
            f"on={on_largest:.3f} (floor 0.80)",
        ),
        ("depends_on", on_depends > 0, f"on={on_depends} (must be > 0)"),
        ("order", on_violations == 0, f"on={on_violations} (must be 0)"),
        ("embed_tokens", tokens_pass, tokens_detail),
    )
    return [{"gate": name, "pass": bool(ok), "detail": detail} for name, ok, detail in rows]


def _print_report(report: dict[str, Any]) -> None:
    """One line per arm, then one line per gate and the overall verdict."""
    for arm in report["arms"]:
        m = arm["metrics"]
        print(
            f"{arm['arm']}: status={arm['status']} mode={arm['embedding_mode']} "
            f"chunks={m['chunks']} deep={m['deep_chunks']} shallow={m['shallow_chunks']}"
        )
    for row in report["gates"]:
        print(f"{'PASS' if row['pass'] else 'FAIL'} {row['gate']}: {row['detail']}")
    print(f"overall: {'PASS' if report['passed'] else 'FAIL'}")


def main(argv: list[str] | None = None) -> int:
    """Run both arms on one book; exit 0 only when every gate passes."""
    parser = argparse.ArgumentParser(
        description="Plan off vs on on one book: ingest both arms, score the gates."
    )
    parser.add_argument("--pdf", type=Path, required=True, help="The book to ingest twice.")
    parser.add_argument("--work-dir", type=Path, required=True, help="DuckDB file directory.")
    parser.add_argument("--parser", default="pypdf", help="The page parser (default pypdf).")
    parser.add_argument("--ollama-host", default=None, help="Override embedding.base_url.")
    parser.add_argument("--json", action="store_true", help="Print the JSON report.")
    args = parser.parse_args(argv)
    work_dir = args.work_dir.expanduser()
    work_dir.mkdir(parents=True, exist_ok=True)
    ensure_ollama(arm_config(False, work_dir / "off.duckdb", args.parser, args.ollama_host))
    targets = probe_plan(args.pdf)
    off = asyncio.run(
        run_arm(args.pdf, work_dir, "off", False, args.parser, args.ollama_host, targets)
    )
    on = asyncio.run(
        run_arm(args.pdf, work_dir, "on", True, args.parser, args.ollama_host, targets)
    )
    verdicts = gate_verdict(
        off["metrics"], on["metrics"], off.get("token_usage"), on.get("token_usage")
    )
    report = {
        "pdf": str(args.pdf),
        "parser": args.parser,
        "passed": all(row["pass"] for row in verdicts),
        "gates": verdicts,
        "arms": [off, on],
    }
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        _print_report(report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
