"""One plain-English line on the degraded-to-ready transition (issue #655).

The embedder's honesty note (``OllamaEmbedder.last_note``) is set when a
call degrades and cleared when a call succeeds. The clear was silent: a
recovered embedder never said so. This helper logs the transition once
per embed call, only when a backend call really answered.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def note_recovered(previous: str | None, current: str | None) -> tuple[None, None]:
    """Clear the note; log the transition when the last call was degraded.

    ``previous`` is the note carried into the call, ``current`` is the
    note state at the moment a backend call succeeded. The pair return
    resets both, so one call logs at most one line.
    """
    if previous and not current:
        logger.info(
            "Ollama answers again; the embedder is ready. The last degraded note was: %s",
            previous,
        )
    return None, None
