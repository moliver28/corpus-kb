"""The textbook scan front door (textbook-ingestion program, Wave 2C).

``corpus-kb textbook scan <path>`` walks recursive *.pdf and prints the
candidacy table (score desc, path asc). A lifecycle command family, not
a catalogue op: the scan core lives in ``ingestion.textbook_scan``, this
module owns output and the pypdf log filter only. It imports
corpus_kb.cli nowhere, so the cli/__init__ registration stays acyclic.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from corpus_kb.cli._plumbing import EXIT_OK

if TYPE_CHECKING:
    from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
    from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
    from corpus_kb.ingestion.textbook_scan import ScanResult

textbook_app = typer.Typer(help="Textbook scans over local PDF files")


class _FontChatterFilter(logging.Filter):
    """Drop the fontTools warning flood pypdf emits on some PDFs."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "fonttools" not in record.getMessage().lower()


def _quiet_pdf_chatter() -> None:
    """Attach the font-chatter filter to the pypdf loggers (CLI layer)."""
    for name in ("pypdf", "pypdf._cmap"):
        logging.getLogger(name).addFilter(_FontChatterFilter())


def register(app: typer.Typer) -> None:
    """Attach the textbook command family to the main Typer app."""
    app.add_typer(textbook_app, name="textbook")


@textbook_app.command("scan")
def scan(
    path: str = typer.Argument(..., help="A PDF file, or a directory to walk for *.pdf"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Score PDFs for textbook signals; list candidates by score."""
    # Loaded on first use (Wave 0c): the scan stack costs about 100 ms of
    # import time, and only a real scan pays it — never the boot path.
    from corpus_kb.cli.cli_ingest import _finish
    from corpus_kb.errors import CorpusError
    from corpus_kb.ingestion.textbook_scan import scan_path

    _quiet_pdf_chatter()
    try:
        results = scan_path(path)
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        print(f"  {exc.remediation}")
        return _finish(exc.cli_exit)
    if json_output:
        print(json.dumps(_as_dict(results), indent=2))
        return EXIT_OK
    candidates = [result for result in results if result.candidate]
    print(f"textbook scan: {len(results)} pdf files, {len(candidates)} candidates")
    for result in results:
        band = "" if result.candidate else " (not a candidate)"
        note = f" {result.detail}" if result.detail else ""
        print(f"  {result.score:.2f}  {result.pages:>5} pages  {result.path}{band}{note}")
    return EXIT_OK


def _as_dict(results: list[ScanResult]) -> dict[str, object]:
    """The machine shape: one row per PDF, scan order preserved."""
    rows: list[dict[str, object]] = [
        {
            "path": result.path,
            "pages": result.pages,
            "score": result.score,
            "candidate": result.candidate,
            "signals": dict(result.signals),
            "detail": result.detail,
        }
        for result in results
    ]
    return {"status": "success", "count": len(rows), "results": rows}


def _read_plan_book(path: Path) -> tuple[str, list[str], list[OutlineBookmark]]:
    """One book's title, per-page texts, and bookmarks, read with pypdf."""
    from corpus_kb.errors import DependencyMissingError, ValidationError
    from corpus_kb.ingestion.strategies.textbook_pages import hush_pdf_logs, open_pdf, read_outline

    reader, note = open_pdf(path)
    if reader is None:
        if "scan" in (note or ""):
            raise DependencyMissingError(
                "pypdf is not installed. The plan needs the [scan] extra.",
                remediation="Install the [scan] extra: pip install 'corpus-kb[scan]'. Then retry.",
            )
        raise ValidationError(f"The file did not open as a PDF: {path}")
    pages: list[str] = []
    with hush_pdf_logs():
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
    return path.stem, pages, read_outline(reader)


def _textbook_cache_dir() -> Path:
    """The configured textbook cache directory, expanded."""
    from corpus_kb.cli.cli_ingest import _load_config
    from corpus_kb.ingestion.strategies.textbook_settings import settings_from

    return Path(str(settings_from(_load_config()).cache_dir)).expanduser()


def _plan_row(block: PlanNode) -> dict[str, object]:
    """The machine shape for one planned block."""
    return {
        "path": block.path_key,
        "role": block.role,
        "policy": block.policy,
        "review": block.review,
        "override": block.override,
        "start_page": block.node.start_page,
        "end_page": block.node.end_page,
        "est_tokens": block.est_tokens,
    }


def _print_plan_text(plan: TextbookPlan, saved_path: Path | None) -> None:
    """The plain report: header, totals by policy, one row per block."""
    from corpus_kb.ingestion.strategies.textbook_plan import POLICIES, summary_dict

    totals = summary_dict(plan)
    review = totals["review_count"]
    blocks = len(plan.nodes)
    print(
        f"textbook plan: {plan.title}, {plan.page_count} pages, {blocks} blocks, {review} to review"
    )
    for policy in POLICIES:
        count = sum(1 for block in plan.nodes if block.policy == policy)
        tokens = sum(block.est_tokens for block in plan.nodes if block.policy == policy)
        print(f"  {policy}: {count} blocks, {tokens} est tokens")
    for block in plan.nodes:
        star = "*" if block.review else ""
        print(
            f"  {block.node.start_page}-{block.node.end_page}  {block.role}{star}"
            f"  {block.policy}  {block.est_tokens}  {block.path_key}"
        )
    if saved_path is not None:
        print(f"plan saved: {saved_path}")
    print("Edit the plan file to set overrides. Set textbook.plan_enabled: true to use it.")


@textbook_app.command("plan")
def plan_command(
    path: str = typer.Argument(..., help="A PDF file to plan before you ingest it"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
    write: bool = typer.Option(False, "--write", help="Save the plan under the textbook cache"),
    budget_tokens: int | None = typer.Option(
        None, "--budget-tokens", min=1, help="Demote blocks until the estimated spend fits"
    ),
    policy_name: str = typer.Option("conservative", "--policy", help="conservative or aggressive"),
) -> int:
    """Print the book's block tree with roles, policies, and token estimates."""
    from corpus_kb.cli.cli_ingest import _finish
    from corpus_kb.errors import CorpusError, ValidationError
    from corpus_kb.ingestion.strategies.textbook_cache import file_sha256
    from corpus_kb.ingestion.strategies.textbook_plan import (
        AGGRESSIVE_POLICY,
        DEFAULT_POLICY,
        PLAN_SCHEMA,
        load_plan,
        make_plan,
        overrides_from,
        save_plan,
        summary_dict,
    )
    from corpus_kb.ingestion.strategies.textbook_roles import CANDIDATE_HEADINGS, label_roles
    from corpus_kb.ingestion.strategies.textbook_toc import build_toc_tree

    pdf = Path(path)
    try:
        if not pdf.exists():
            raise ValidationError(f"The plan path does not exist: {pdf}")
        if policy_name not in ("conservative", "aggressive"):
            raise ValidationError("The policy must be conservative or aggressive.")
        _quiet_pdf_chatter()
        title, page_texts, bookmarks = _read_plan_book(pdf)
        digest = file_sha256(pdf)
        nodes = build_toc_tree(bookmarks, page_texts, CANDIDATE_HEADINGS)
        labels = label_roles(nodes)
        table = AGGRESSIVE_POLICY if policy_name == "aggressive" else DEFAULT_POLICY
        cache_dir = _textbook_cache_dir()
        saved = load_plan(cache_dir, digest)
        overrides = overrides_from(saved) if saved is not None else {}
        # No explicit budget pins the gloss cover's spend, the same
        # budget the ingest builds, so the preview matches the ingest.
        plan = make_plan(
            title,
            digest,
            page_texts,
            nodes,
            labels,
            policy_name=policy_name,
            table=table,
            budget_tokens=budget_tokens,
            overrides=overrides,
            pin_cover=True,
        )
        saved_path = save_plan(plan, cache_dir) if write else None
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        print(f"  {exc.remediation}")
        return _finish(exc.cli_exit)
    if json_output:
        body: dict[str, object] = {
            "schema": PLAN_SCHEMA,
            "path": str(pdf),
            "title": plan.title,
            "pages": plan.page_count,
            "policy_name": plan.policy_name,
            "budget_tokens": plan.budget_tokens,
            "totals": summary_dict(plan),
            "nodes": [_plan_row(block) for block in plan.nodes],
        }
        if saved_path is not None:
            body["saved"] = str(saved_path)
        print(json.dumps(body, indent=2))
        return EXIT_OK
    _print_plan_text(plan, saved_path)
    return EXIT_OK
