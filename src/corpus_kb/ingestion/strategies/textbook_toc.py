"""The block tree for a textbook plan: bookmarks and heading lines, in page
order, with parent links and each block's own text. Pages are 1-based."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field

from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark

ROLES = (
    "concept",
    "summary",
    "key_terms",
    "exercises",
    "references",
    "index",
    "front_matter",
    "appendix",
)
ROLE_INDEX = {role: index for index, role in enumerate(ROLES)}
MIN_BLOCK_CHARS = 200
SEPARATOR = " / "

_NUMBERING = re.compile(
    r"(?i:^(?:\d+(?:\.\d+)*[.)]?|chapter\s+[\divxlc]+[.:]?|appendix\s+[a-z0-9]+\s*[.:]?)\s+)"
)


@dataclass
class TocNode:
    """One block of a book. ``end_page`` includes the child blocks. ``kind``
    is ``"bookmark"``, ``"heading"``, or ``"root"``; ``text`` is own content.
    Identity is title, level, pages, and parent only.
    """

    title: str
    level: int
    kind: str = field(compare=False)
    start_page: int
    end_page: int
    parent: int | None
    text: str = field(compare=False)


@dataclass
class TextPiece:
    """One owned slice of one page."""

    node: int
    page: int
    text: str


def normalize_title(text: str) -> str:
    """Collapse whitespace, strip the ends, and drop any trailing ``*``."""
    title = " ".join(text.split())
    return title.rstrip("*").rstrip() or title


def strip_numbering(title: str) -> str:
    """Drop a leading section, chapter, or appendix number from a title."""
    match = _NUMBERING.match(normalize_title(title))
    return match.string[match.end() :] if match else normalize_title(title)


def _key(text: str) -> str:
    """The case-folded form that titles and heading lines compare on."""
    return normalize_title(text).casefold()


def _bookmark_nodes(bookmarks: Sequence[OutlineBookmark], last: int) -> list[TocNode]:
    """One node per bookmark, in page order, with depth and parent set."""
    rows = [
        (min(max(bookmark.page, 1), last), bookmark.level, normalize_title(bookmark.title))
        for bookmark in bookmarks
    ]
    rows.sort(key=lambda row: row[0])
    nodes: list[TocNode] = []
    for page, given, title in rows:
        level = min(given, nodes[-1].level + 1) if nodes else 0
        parent = next((i for i in range(len(nodes) - 1, -1, -1) if nodes[i].level < level), None)
        nodes.append(TocNode(title, level, "bookmark", page, page, parent, ""))
    return nodes


def _add_headings(
    nodes: list[TocNode], page_texts: Sequence[str], candidates: set[str]
) -> list[TocNode]:
    """Open a heading block at each candidate line, under the open bookmark.

    A bookmark's own title line is consumed first. The result is in page order.
    """
    by_page: dict[int, list[int]] = defaultdict(list)
    for index, node in enumerate(nodes):
        by_page[node.start_page].append(index)
    started = 0
    for page, text in enumerate(page_texts, start=1):
        pending: deque[int] = deque(by_page.get(page, ()))
        started += len(pending)
        if not started:
            continue
        parent = started - 1
        for line in text.splitlines():
            key = _key(line)
            if pending and key == _key(nodes[pending[0]].title):
                pending.popleft()
            elif key in candidates:
                level = nodes[parent].level + 1
                node = TocNode(normalize_title(line), level, "heading", page, page, parent, "")
                nodes.append(node)
    order = sorted(range(len(nodes)), key=lambda index: nodes[index].start_page)
    position = {old: new for new, old in enumerate(order)}
    ordered = [nodes[old] for old in order]
    for node in ordered:
        if node.parent is not None:
            node.parent = position[node.parent]
    return ordered


def _close_ranges(nodes: list[TocNode], last: int) -> None:
    """Set ``end_page``: the page before the next block, or the last page."""
    children: dict[int, list[int]] = defaultdict(list)
    for index, node in enumerate(nodes):
        if node.parent is not None:
            children[node.parent].append(index)
    for index in range(len(nodes) - 1, -1, -1):
        end = nodes[index + 1].start_page - 1 if index + 1 < len(nodes) else last
        ends = [nodes[index].start_page, end, *(nodes[c].end_page for c in children[index])]
        nodes[index].end_page = max(ends)


def _set_texts(nodes: list[TocNode], page_texts: Sequence[str]) -> None:
    """Give every node the joined text of the pieces it owns."""
    owned: dict[int, list[str]] = defaultdict(list)
    for piece in attribute_pages(nodes, page_texts):
        owned[piece.node].append(piece.text)
    for index, node in enumerate(nodes):
        node.text = "\n".join(owned[index])


def _drop_short_headings(nodes: list[TocNode]) -> list[TocNode]:
    """Remove heading blocks under ``MIN_BLOCK_CHARS`` own characters. Their
    pieces return to their parent on the next ``attribute_pages`` run.
    """
    headings = (i for i, node in enumerate(nodes) if node.kind == "heading")
    short = [i for i in headings if len(nodes[i].text) < MIN_BLOCK_CHARS]
    if not short:
        return nodes
    kept = [node for i, node in enumerate(nodes) if i not in short]
    for node in kept:
        if node.parent is not None:
            node.parent -= sum(1 for i in short if i < node.parent)
    return kept


def build_toc_tree(
    bookmarks: Sequence[OutlineBookmark],
    page_texts: Sequence[str],
    candidate_headings: frozenset[str],
    root_title: str = "(whole book)",
) -> list[TocNode]:
    """Build the block tree of one book.

    A ``candidate_headings`` page line opens a heading block. No bookmarks
    gives one ``root`` block over every page.
    """
    last = max(len(page_texts), 1)
    if not bookmarks:
        text = "\n".join(page for page in page_texts if page.strip())
        return [TocNode(root_title, 0, "root", 1, last, None, text)]
    nodes = _bookmark_nodes(bookmarks, last)
    nodes = _add_headings(nodes, page_texts, {heading.casefold() for heading in candidate_headings})
    _close_ranges(nodes, last)
    _set_texts(nodes, page_texts)
    nodes = _drop_short_headings(nodes)
    _set_texts(nodes, page_texts)
    return nodes


def page_owner(nodes: Sequence[TocNode], page: int) -> int | None:
    """The block that owns the start of ``page``, or ``None`` when none is open.

    The deepest block starting there wins, then the still-open earlier block.
    """
    owner: int | None = None
    for index, node in enumerate(nodes):
        if node.start_page > page:
            break
        if node.end_page >= page and (node.kind != "heading" or node.start_page < page):
            owner = index
    return owner


def attribute_pages(nodes: Sequence[TocNode], page_texts: Sequence[str]) -> list[TextPiece]:
    """Cut each page into pieces with one owner block each. A heading line
    ends the open piece, starts the heading block's piece, and is dropped.
    Unsplit pages keep their text. Blank pieces are not returned.
    """
    titles = {i: _key(n.title) for i, n in enumerate(nodes) if n.kind == "heading"}
    starting: dict[int, deque[int]] = defaultdict(deque)
    for index in titles:
        starting[nodes[index].start_page].append(index)
    pieces: list[TextPiece] = []
    for page, text in enumerate(page_texts, start=1):
        owner = page_owner(nodes, page)
        if owner is None:
            continue
        lines = text.splitlines()
        cuts: list[tuple[int, int]] = []
        for number, line in enumerate(lines):
            queue = starting.get(page)
            if queue and _key(line) == titles[queue[0]]:
                cuts.append((number, queue.popleft()))
        if not cuts:
            if text.strip():
                pieces.append(TextPiece(owner, page, text))
            continue
        start = 0
        for number, heading in cuts:
            _add_piece(pieces, owner, page, lines[start:number])
            owner, start = heading, number + 1
        _add_piece(pieces, owner, page, lines[start:])
    return pieces


def _add_piece(pieces: list[TextPiece], owner: int, page: int, lines: Sequence[str]) -> None:
    """Append one piece when its text is not blank."""
    if body := "\n".join(lines).strip():
        pieces.append(TextPiece(owner, page, body))


def node_path(nodes: Sequence[TocNode], index: int) -> list[str]:
    """The titles from the root block down to block ``index``."""
    path: list[str] = []
    current: int | None = index
    while current is not None:
        path.append(nodes[current].title)
        current = nodes[current].parent
    path.reverse()
    return path


def path_key(nodes: Sequence[TocNode], index: int) -> str:
    """The path of block ``index`` as one string."""
    return SEPARATOR.join(node_path(nodes, index))
