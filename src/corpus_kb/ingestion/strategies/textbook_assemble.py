"""Pure assembly for the textbook strategy: parsed windows to chunks.

No I/O and no parser imports — synthetic window records drive every test.
The pass order is fixed:

1. :func:`flatten_windows` concatenates window records in order and drops
   repeated pages (first window wins); page numbers are the dedupe key.
2. :func:`assign_sections` walks items in page order. Docling labels are
   primary: a ``section_header``/``title`` item opens the section. pypdf
   outline bookmarks fill the gaps where labels are thin. A window that
   starts mid-section carries the open title — the walk never resets.
3. :func:`section_blocks` merges consecutive same-section items into
   blocks that record each item's char span (and page).
4. :func:`plan_chunks` packs whole blocks up to the token budget and
   emits every chunk — packed or hard-split — through ``make_chunk``
   (``textbook_pack``): pages are the true first and last pages the
   chunk's char span touches, and ``heading_path`` carries the section
   title. Chunk texts are exact ``document_text`` slices by construction.
   ``citations`` adds a plain ``citation`` string. A planned block's toc
   path is prepended to the text as one header line, and its tokens are
   reserved inside the same budget.

Honest limits: a section spanning many windows keeps its opening title,
and headers Docling missed inside later windows stay unfilled. Bookmarks
are the only global structure a windowed parse can see. A planned block
carries its toc path, role, and policy through to chunk metadata.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...chunking.hierarchy import CHARS_PER_TOKEN, Segment, estimate_tokens
from ..base import PlannedChunk
from .textbook_pack import PageSpan, UnitMap, bounded_pieces, insight_fields, make_chunk
from .textbook_pages import OutlineBookmark, PageItem, WindowRecord

#: Docling labels that open a section (primary structure signal).
HEADER_LABELS = frozenset({"section_header", "title"})

_JOIN = "\n\n"


@dataclass(frozen=True)
class SectionBlock:
    """One merged run of same-section items across any number of windows.

    ``pages`` records item spans inside ``text``; empty when only the
    block-level range is known. Planned blocks carry ``path``/``role``.
    """

    title: str | None
    start_page: int
    end_page: int
    text: str
    pages: tuple[tuple[int, int, int], ...] = ()
    path: tuple[str, ...] = ()
    role: str | None = None
    policy: str | None = None


def flatten_windows(records: list[WindowRecord]) -> list[PageItem]:
    """Window records in order, page-ordered, deduped by page (first wins)."""
    items: list[PageItem] = []
    seen: set[int] = set()
    for record in records:
        parsed: set[int] = set()
        for item in sorted(record.items, key=lambda one: one.page):
            if item.page in seen:
                continue
            parsed.add(item.page)
            items.append(item)
        seen |= parsed
    return items


def assign_sections(
    items: list[PageItem], bookmarks: list[OutlineBookmark]
) -> list[tuple[PageItem, str | None]]:
    """Pair every item with its section title (labels primary, bookmarks fill).

    A bookmark fills a page only when that page has no header item — the
    one place Docling labels are thin. Every other page inherits the
    open section, so a seam carries across windows.
    """
    anchored = {bookmark.page: bookmark.title for bookmark in bookmarks if bookmark.title}
    header_pages = {
        item.page for item in items if item.label in HEADER_LABELS and item.text.strip()
    }
    current: str | None = None
    paired: list[tuple[PageItem, str | None]] = []
    for item in items:
        title = item.text.strip()
        if item.label in HEADER_LABELS and title:
            current = title
        elif item.page in anchored and item.page not in header_pages:
            current = anchored[item.page]
        paired.append((item, current))
    return paired


def append_item(
    blocks: list[SectionBlock],
    title: str | None,
    item_text: str,
    page: int,
    *,
    path: tuple[str, ...] = (),
    role: str | None = None,
    policy: str | None = None,
) -> None:
    """Merge one item's text into the open block, or open a new block.

    Blocks merge only when title and path are equal (a planned block
    also compares its toc path); a merged block keeps its open role and
    policy. Spans tile the block text: the open item's span grows over
    the join, the new item's span stays exact. Empty text is the
    caller's job to skip.
    """
    previous = blocks[-1] if blocks else None
    if previous is not None and (previous.title, previous.path) == (title, path):
        offset = len(previous.text) + len(_JOIN)
        last_start, _, last_page = previous.pages[-1]
        blocks[-1] = SectionBlock(
            title=title,
            start_page=previous.start_page,
            end_page=max(previous.end_page, page),
            text=_JOIN.join((previous.text, item_text)),
            pages=(
                *previous.pages[:-1],
                (last_start, offset, last_page),
                (offset, offset + len(item_text), page),
            ),
            path=previous.path,
            role=previous.role,
            policy=previous.policy,
        )
        return
    first = (0, len(item_text), page)
    blocks.append(
        SectionBlock(title, page, page, item_text, (first,), path=path, role=role, policy=policy)
    )


def section_blocks(pairs: list[tuple[PageItem, str | None]]) -> list[SectionBlock]:
    """Merge consecutive same-section items into blocks (empty text dropped).

    Each block records its items' ``(start, end, page)`` char spans so
    any char range maps to its true pages.
    """
    blocks: list[SectionBlock] = []
    for item, title in pairs:
        if not item.text.strip():
            continue
        append_item(blocks, title, item.text, item.page)
    return blocks


def plan_chunks(
    blocks: list[SectionBlock],
    strategy: str,
    budget_chars: int,
    warnings: list[str],
    *,
    citations: bool = False,
    units: UnitMap | None = None,
) -> tuple[str, list[PlannedChunk]]:
    """Pack section blocks into budget-bounded chunks with true page metadata.

    Returns ``(document_text, chunks)``. ``document_text`` is the
    ``\\n\\n``-join of the block texts; whole blocks pack greedily up to
    the budget, and one oversized block hard-splits at word boundaries
    through :func:`bounded_pieces`. Every chunk goes through
    :func:`make_chunk`: its pages are the true pages its char span
    touches, its heading path is its opening block's title, and its
    text is an exact slice. A planned block prepends its toc path as
    one header line, with the header's tokens reserved. ``citations``
    adds the ``citation`` string; ``units`` adds the ``units`` list.
    Flag-off (both default) leaves metadata unchanged.
    """
    target_tokens = max(1, budget_chars // CHARS_PER_TOKEN)
    segments: list[Segment] = []
    page_map: list[PageSpan] = []
    cursor = 0
    for block in blocks:
        end = cursor + len(block.text)
        segments.append(Segment(text=block.text, start_char=cursor, end_char=end, kind="section"))
        if block.pages:
            page_map.extend(
                (cursor + start, cursor + stop, page, page) for start, stop, page in block.pages
            )
        else:
            page_map.append((cursor, end, block.start_page, block.end_page))
        cursor = end + len(_JOIN)
    document_text = _JOIN.join(block.text for block in blocks)

    chunks: list[PlannedChunk] = []
    current: list[tuple[Segment, SectionBlock]] = []
    used = 0

    def draft(start: int, end: int, block: SectionBlock, index: int) -> PlannedChunk:
        path, extra = insight_fields(block.path, block.role, block.policy)
        header = " > ".join(block.path) if path is not None else None
        return make_chunk(
            document_text,
            strategy,
            page_map,
            start,
            end,
            block.title,
            index,
            citation=citations,
            units=units,
            path=path,
            extra=extra,
            header=header,
        )

    def emit() -> None:
        nonlocal current, used
        if not current:
            return
        chunks.append(
            draft(current[0][0].start_char, current[-1][0].end_char, current[0][1], len(chunks))
        )
        current = []
        used = 0

    for segment, block in zip(segments, blocks, strict=True):
        header = " > ".join(block.path) if block.role is not None else None
        reserve = estimate_tokens(f"{header}\n") if header else 0
        tokens = estimate_tokens(segment.text) + reserve
        if tokens > target_tokens:
            emit()
            warnings.append(
                f"pages {block.start_page} to {block.end_page} exceed the token budget; split"
            )
            for piece in bounded_pieces(
                segment,
                max(1, target_tokens - reserve),
                max(1, budget_chars - reserve * CHARS_PER_TOKEN),
            ):
                chunks.append(draft(piece.start_char, piece.end_char, block, len(chunks)))
            continue
        if current and used + tokens > target_tokens:
            emit()
        current.append((segment, block))
        used += tokens
    emit()
    return document_text, chunks
