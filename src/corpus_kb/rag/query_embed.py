"""The query-side embed wall-clock deadline (degraded program W9a-1).

A query must never wait on a wedged backend for the 120 second ingest
budget. The deadline here wraps the query embed job: on expiry the
caller serves the lexical arm and records the degraded note. The four
httpx transport timeouts on the embedder stay the transport bound; the
thread left behind by an expired job stops at that bound.

The deadline constant lives on the embedder (``QUERY_EMBED_DEADLINE_SECONDS``)
next to the ingest budget it is read against.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar

import corpus_kb.rag.embedder as embedder_module

_T = TypeVar("_T")


def fast_fail_note(deadline_seconds: float) -> str:
    """The plain-English note a fast-fail leaves in the search envelope."""
    seconds = max(1, round(deadline_seconds))
    return (
        f"Query embed stopped at the {seconds} second deadline. The lexical arm served the results."
    )


async def embed_query_with_deadline(
    job: Callable[[], _T],
    deadline_seconds: float | None = None,
) -> tuple[_T | None, str | None]:
    """Run one query embed job under the query wall-clock deadline.

    The job runs off the event loop, so a slow backend cannot block
    other requests. Returns ``(value, None)`` on success, ``(None, note)``
    when the deadline expired. The constant is read at call time, so a
    test can pin a shorter deadline on the embedder module.
    """
    deadline = (
        embedder_module.QUERY_EMBED_DEADLINE_SECONDS
        if deadline_seconds is None
        else deadline_seconds
    )
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, job)
    try:
        return await asyncio.wait_for(future, deadline), None
    except TimeoutError:
        return None, fast_fail_note(deadline)
