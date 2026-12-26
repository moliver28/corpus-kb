"""Textbook strategy: windowed parsing for large PDFs.

The gate claims PDFs at or above ``textbook.min_pages`` pages (the pypdf
probe). Parsing runs in windows of ``textbook.window_pages`` pages — one
``DocumentConverter.convert`` call per window — and each parsed window
caches on disk under ``textbook.cache_dir``, keyed by parser version,
file sha256, and window index, so retries and resumes skip parsed
windows.

Detection note (honest): the registry's ``detect()`` sees only the file
name and the text head, never the file, so the page-count gate cannot
run there. ``detect`` claims the ``.pdf`` suffix; ``build_chunks`` runs
the real page gate, falling back to the default plan below ``min_pages``.

Seam rule: when a window starts mid-section, the previous window's open
section title carries, and content repeated across a boundary dedupes
by page (first window wins). Bookmarks are the only global structure a
windowed parse sees (docling discussion #2744); they only fill pages
where labels are thin.

Degrade paths, never a crash: without a parser's extra (``docling``,
``ocr-vl`` for the paddle challenger) the strategy warns once and
parses windows with pypdf only; without the ``[scan]`` extra, or below
``min_pages``, it falls back to the default plan. A heavy parser can
crash the process on scanned pages, so each window parses in a spawned
child when ``window_subprocess`` is set; the parent never imports the
parser. One loaded worker serves the windows by default (#270), so the
model loads once. A lost window takes the pypdf path (issue #219). The
window cache evicts its oldest files past ``cache_max_mb``. Every parsed
window leaves a :class:`WindowOutcome` (parser, cache hit, warnings)
whose fold becomes the conditional ``textbook`` envelope key. With
``plan_enabled`` the planned assemble step (``textbook_planned``)
replaces the block build: chunks come from kept plan blocks only.

The parser registry is the ``_PARSER_SEAMS`` table in ``textbook_registry.py``:
one row per optional extra, each pointing at that parser's check and
window seams. With ``structured_output`` on, chunks over table pages
carry a ``units`` key (tables only; never a search-result field).
Seams: docling in ``textbook_windows.py``, paddle in ``textbook_paddle.py``,
assembly in ``textbook_assemble.py``, cache in ``textbook_cache.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..base import TOKEN_BUDGET_CHARS, ChunkPlan, DetectResult, SourceProfile
from .default import DefaultStrategy
from .textbook_assemble import assign_sections, flatten_windows, plan_chunks, section_blocks
from .textbook_cache import (
    CacheKey,
    file_sha256,
    load_window_cache,
    prune_window_cache,
    save_window_cache,
    window_ranges,
)
from .textbook_outcomes import WindowOutcome, summarize
from .textbook_pack import page_units
from .textbook_pages import PageItem, WindowRecord, open_pdf, parse_window_pypdf, read_outline
from .textbook_planned import build_planned_chunks, planned_summary
from .textbook_registry import _PARSER_SEAMS, PARSER_VERSIONS, parser_key
from .textbook_settings import TextbookSettings, settings_from

TEXTBOOK_STRATEGY_NAME = "textbook"

_PDF_SUFFIX_SCORE = 0.55
_HINT_SCORE = 0.2


class TextbookStrategy:
    """Windowed, cached, structure-aware chunking for large PDFs."""

    name = TEXTBOOK_STRATEGY_NAME

    def detect(self, source_type_hint: str | None, filename: str, head: str) -> DetectResult:
        """Claim PDF file names; the page gate refines at build time."""
        del head
        if not (filename or "").lower().endswith(".pdf"):
            return DetectResult(0.0, "no pdf signal")
        confidence = _PDF_SUFFIX_SCORE
        if source_type_hint == TEXTBOOK_STRATEGY_NAME:
            confidence += _HINT_SCORE
        return DetectResult(min(confidence, 1.0), "pdf-suffix")

    def _empty(
        self, reason: str, warnings: list[str], summary: dict[str, object] | None = None
    ) -> ChunkPlan:
        """An honest empty plan (non-file sources, missing files, no text)."""
        return ChunkPlan(
            strategy=self.name, empty_reason=reason, warnings=warnings, textbook_summary=summary
        )

    def build_chunks(self, raw: str, filename: str, profile: SourceProfile) -> ChunkPlan:
        """Gate on page count, parse in cached windows, assemble chunks."""
        warnings: list[str] = []
        if not profile.is_file:
            return self._empty("textbook parsing requires a file source", warnings)
        path = Path(profile.path)
        if not path.exists():
            return self._empty("the source file does not exist", warnings)
        settings = settings_from(profile.config)
        reader, note = open_pdf(path)
        if reader is None or note is not None:
            return self._fallback(
                raw, filename, profile, warnings, f"textbook gate: {note}; used default chunking"
            )
        page_count = len(reader.pages)
        if page_count < settings.min_pages:
            note = (
                f"textbook gate: the PDF has {page_count} pages, below "
                f"the {settings.min_pages} page minimum; used default chunking"
            )
            return self._fallback(raw, filename, profile, warnings, note)
        bookmarks = read_outline(reader)
        digest = file_sha256(path)
        outcomes = self._parse_windows(path, reader, digest, page_count, settings, warnings)
        items = flatten_windows([outcome.record for outcome in outcomes])
        if not items:
            return self._empty("no text recovered from the pdf", warnings, summarize(outcomes))
        if settings.plan_enabled:
            # Flag on: the planned assemble step owns the block build.
            document_text, chunks, book_plan = build_planned_chunks(
                items, bookmarks, path.stem, digest, settings, warnings
            )
            summary = planned_summary(summarize(outcomes), book_plan)
            return ChunkPlan(
                strategy=self.name,
                chunks=chunks,
                document_text=document_text,
                warnings=warnings,
                textbook_summary=summary,
                textbook_plan=book_plan,
            )
        blocks = section_blocks(assign_sections(items, bookmarks))
        document_text, chunks = plan_chunks(
            blocks,
            TEXTBOOK_STRATEGY_NAME,
            TOKEN_BUDGET_CHARS,
            warnings,
            citations=settings.citations,
            units=page_units(items),
        )
        return ChunkPlan(
            strategy=self.name,
            chunks=chunks,
            document_text=document_text,
            warnings=warnings,
            textbook_summary=summarize(outcomes),
        )

    def _parse_windows(
        self,
        path: Path,
        reader: Any,
        digest: str,
        page_count: int,
        settings: TextbookSettings,
        warnings: list[str],
    ) -> list[WindowOutcome]:
        """Parse every window, cache writes after each, cache hits skip.

        In-process mode loads the parser's model only when a window
        needs it; subprocess mode only probes the module spec. The
        parser falls back per book (missing extra, one warning) or per
        window (a failed parse, one warning each). A degraded window
        caches under its parser, so a later run with the extra
        re-parses it. Each window yields one outcome: its record, the
        parser that served it, whether the cache did, and that window's
        warnings.
        """
        structured = settings.structured_output
        parser_name = settings.parser if settings.parser in PARSER_VERSIONS else "docling"
        if settings.parser not in PARSER_VERSIONS:
            warnings.append(f"unknown textbook.parser '{settings.parser}'; used docling")
        cache_dir = Path(settings.cache_dir).expanduser()
        if settings.cache_max_mb > 0:
            prune_window_cache(cache_dir, settings.cache_max_mb)
        outcomes: list[WindowOutcome] = []
        seam = _PARSER_SEAMS.get(parser_name)
        state: Any | None = None
        primary_active = seam is not None
        confirmed = seam is None  # the pypdf parser needs no extra check
        for index, (start, end) in enumerate(window_ranges(page_count, settings.window_pages)):
            active = parser_name if primary_active else "pypdf"
            cached = self._cached_record(cache_dir, digest, index, active, start, end, structured)
            if cached is not None:
                outcomes.append(cached)
                continue
            if not confirmed:
                confirmed = True
                if seam is not None:
                    primary_active, state = seam.confirm(settings, state, warnings)
                    active = parser_name if primary_active else "pypdf"
                    cached = self._cached_record(
                        cache_dir, digest, index, active, start, end, structured
                    )
                    if cached is not None:
                        outcomes.append(cached)
                        continue
            window_warnings: list[str] = []
            items: list[PageItem] | None = None
            if seam is not None and primary_active:
                items = seam.parse_window(settings, state, path, start, end, index, window_warnings)
            effective = active if items is not None else "pypdf"
            if items is None:
                items = parse_window_pypdf(reader, start, end, window_warnings)
            warnings.extend(window_warnings)
            record = WindowRecord(start_page=start, end_page=end, items=items)
            key = CacheKey(parser_key(effective, structured), digest, index)
            save_window_cache(key.path(cache_dir), key, record)
            outcomes.append(WindowOutcome(record, effective, False, tuple(window_warnings)))
        return outcomes

    def _cached_record(
        self,
        cache_dir: Path,
        digest: str,
        index: int,
        parser: str,
        start: int,
        end: int,
        structured: bool = False,
    ) -> WindowOutcome | None:
        """The cached window for one parser, or None on a miss.

        The entry carries the ``parser_key`` tag, so a flag-on run reads
        and writes the rich variant's own files; the outcome still names
        the plain parser.
        """
        key = CacheKey(parser_key(parser, structured), digest, index)
        record = load_window_cache(key.path(cache_dir), key, start, end)
        if record is None:
            return None
        return WindowOutcome(record, parser, True, ())

    def _fallback(
        self,
        raw: str,
        filename: str,
        profile: SourceProfile,
        warnings: list[str],
        note: str,
    ) -> ChunkPlan:
        """The default strategy's plan under this strategy's name, with a note."""
        plan = DefaultStrategy().build_chunks(raw, filename, profile)
        plan.strategy = TEXTBOOK_STRATEGY_NAME
        plan.warnings = [*plan.warnings, note]
        return plan
