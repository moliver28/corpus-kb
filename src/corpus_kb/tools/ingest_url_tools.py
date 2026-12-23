"""MCP ``ingest_url`` tool: fetch (or crawl) a website -> run_pipeline.

One handler shared by every surface (MCP tool layer, HTTP
``POST /api/ingest/url``, the socket ``ingest_url`` method, and CLI
``corpus-kb ingest-url``). Lives in its own module (not ``ingest_tools.py``):
that file sits at the 250-line soft limit and this surface set is versioned
separately in the MCP contract snapshot (the ``ingest_surface_tools``
precedent). ``tools.ingest_tools`` re-exports ``ingest_url`` so the
``corpus_kb.tools.ingest_tools`` import path stays the one-stop tool layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

if TYPE_CHECKING:
    import asyncpg

    from ..web.google_slides import GoogleSlidesSettings

from corpus_kb.contracts.model import DEFAULT_TENANT_ID

from ..ingestion.registry import strategy_names
from ..ingestion.source_types import VISIBILITY_VALUES
from ..web.fetch import WebFetchError, fetch_page
from ..web.fetch import crawl as crawl_pages
from ..web.settings import config_from_mapping as web_config_from_mapping
from .ingest_common import load_config_or_pass, run_pipeline
from .ingest_runs import maybe_async_run

__all__ = ["ingest_url"]


async def fetch_slides_pptx(
    url: str,
    settings: GoogleSlidesSettings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Lazy seam over ``web.google_slides.fetch_slides_pptx`` (extra loaded on use)."""
    from ..web.google_slides import fetch_slides_pptx as _fetch_slides_pptx

    return await _fetch_slides_pptx(url, settings, transport=transport)


def _is_google_slides_url(url: str) -> bool:
    """True when the URL names a docs.google.com presentation deck."""
    parts = urlparse(url)
    return parts.scheme in ("http", "https") and parts.netloc == "docs.google.com"


async def _ingest_slides_deck(
    url: str,
    pg_pool: asyncpg.Pool,
    config: dict[str, object],
    tenant_id: str,
    source_type: str | None,
    validate: str | None,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, object]:
    """Ingest one Google Slides deck: Drive export -> pptx pipeline run.

    The aggregate envelope keeps the ingest_url shape (``pages`` holds one
    per-page result), so every surface answers the same contract. A
    missing service account raises the typed ConfigError (taxonomy law 4);
    fetch-layer failures ride the existing WebFetchError error envelope.
    """
    from ..web.google_slides import slides_settings

    settings = slides_settings(config)
    deck_path = await fetch_slides_pptx(url, settings, transport=transport)
    try:
        result = await run_pipeline(
            "",
            "pptx",
            deck_path,
            config,
            pg_pool,
            tenant_id,
            is_file=True,
            strategy_name=source_type,
            validate_mode=validate,
        )
    except Exception as exc:
        result = {
            "status": "error",
            "url": url,
            "message": f"{type(exc).__name__}: {exc}",
        }
    finally:
        Path(deck_path).unlink(missing_ok=True)
    total = 1 if result.get("status") == "success" else 0
    return {
        "status": "success",
        "pages": [result],
        "total_documents": total,
    }


def _validate_strategy_override(source_type: str) -> str | None:
    """Return an error message for an unknown strategy override, else None."""
    if source_type in strategy_names():
        return None
    return (
        f"Unknown source-type strategy '{source_type}'. "
        f"Valid strategies: {', '.join(sorted(strategy_names()))}"
    )


async def ingest_url(
    url: str,
    pg_pool: asyncpg.Pool,
    config: dict[str, object] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    crawl: bool = False,
    source_type: str | None = None,
    validate: str | None = None,
    visibility: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    wait: bool = True,
) -> dict[str, object]:
    """Fetch (or crawl) a website and run the ingest pipeline per page.

    Each page's raw HTML flows through ``run_pipeline`` with document
    source_type "web"; the web_structure strategy wins detection for that
    hint and extracts the page metadata from the HTML itself, so this stays
    a thin fetch+pipeline loop. Per-page failures are caught into the
    aggregate — one bad page never aborts the batch, and crawl-skipped pages
    (raw httpx errors are converted to the structured WebFetchError contract
    inside the fetch layer) come back as per-page error dicts.

    The fetch config comes from the ``web:`` config section (code defaults
    only when keys are absent). ``transport`` injects an httpx transport
    (tests use httpx.MockTransport; production leaves it None).
    ``validate`` is the optional validation gate handed to every page's
    pipeline run (off | advisory | enforce | calibrate); None falls back
    to the active profile's ``validate`` value, then ``off``.
    ``visibility`` stamps public/internal into each page's document
    metadata.

    Returns ``{"status": "success", "pages": [...], "total_documents": N}``
    where ``pages`` holds one run_pipeline result dict (or a structured
    error dict) per fetched page.
    """
    config = load_config_or_pass(config)
    if source_type is not None:
        error = _validate_strategy_override(source_type)
        if error is not None:
            return {"status": "error", "message": error}
    if visibility is not None and visibility not in VISIBILITY_VALUES:
        return {
            "status": "error",
            "message": "Visibility must be public or internal.",
        }
    if visibility is not None:
        document_cfg = config.setdefault("document", {})
        if isinstance(document_cfg, dict):
            document_cfg["visibility"] = visibility

    async def _run() -> dict[str, object]:
        return await _ingest_url_body(
            url, pg_pool, config, tenant_id, crawl, source_type, validate, visibility, transport
        )

    return await maybe_async_run(wait, _run)


async def _ingest_url_body(
    url: str,
    pg_pool: asyncpg.Pool,
    config: dict[str, object],
    tenant_id: str,
    crawl: bool,
    source_type: str | None,
    validate: str | None,
    visibility: str | None,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, object]:
    """The full ingest_url work, callable inline or as a background run.

    The Slides branch lives at the top: a deck URL never fetches web
    pages and never crawls. ``visibility`` is stamped here so the
    background run path stamps identically (issue #716).
    """
    if _is_google_slides_url(url):
        if crawl:
            return {
                "status": "error",
                "message": "A Google Slides URL is one deck. Crawl does not apply.",
            }
        try:
            return await _ingest_slides_deck(
                url, pg_pool, config, tenant_id, source_type, validate, transport
            )
        except WebFetchError as exc:
            return {"status": "error", "message": str(exc)}
    fetch_config = web_config_from_mapping(config.get("web"))
    fetch_errors: list[dict[str, str]] = []
    try:
        if crawl:
            pages = await crawl_pages(url, fetch_config, transport=transport, errors=fetch_errors)
        else:
            pages = [await fetch_page(url, fetch_config, transport=transport)]
    except WebFetchError as exc:
        return {"status": "error", "message": str(exc)}
    if not pages:
        return {"status": "error", "message": f"no pages fetched from {url}"}

    results: list[dict[str, object]] = []
    for page in pages:
        try:
            results.append(
                await run_pipeline(
                    page.html,
                    "web",
                    page.final_url,
                    config,
                    pg_pool,
                    tenant_id,
                    is_file=False,
                    strategy_name=source_type,
                    validate_mode=validate,
                )
            )
        except Exception as exc:
            results.append(
                {
                    "status": "error",
                    "url": page.final_url,
                    "message": f"{type(exc).__name__}: {exc}",
                }
            )
    results.extend({"status": "error", **entry} for entry in fetch_errors)
    total_documents = sum(1 for result in results if result.get("status") == "success")
    envelope: dict[str, object] = {
        "status": "success",
        "pages": results,
        "total_documents": total_documents,
    }
    if visibility is not None:
        # The declared stamp rides the aggregate envelope, so every surface
        # answers what the pages carry (the parity gate compares it).
        envelope["visibility"] = visibility
    return envelope
