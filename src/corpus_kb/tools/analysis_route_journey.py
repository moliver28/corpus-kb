"""The ladder receipt on the analysis route envelope (issue #432).

``corpus-kb doctor`` computes the ONE next step and the runnable-method
count from the method register plus a probed build state. The route
reuses that exact matrix: after every route answer, the envelope
carries a ``journey`` receipt — the same rows the doctor prints, so a
novice sees the ladder move after each analysis run.

The key is unconditional: when the build state cannot be read (storage
down, migrations absent), the receipt carries one honest ``skipped``
row instead of a guess. The receipt is additive and read-only; it never
changes the route answer itself.
"""

from __future__ import annotations

import os
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from corpus_kb._setup.doctor_checks import STATUS_SKIPPED
from corpus_kb._setup.doctor_engine import resolved_backend
from corpus_kb._setup.doctor_journey import build_journey_checks
from corpus_kb._setup.doctor_journey_state import read_build_state

if TYPE_CHECKING:
    from corpus_kb.analysis.method_register import MethodRegister

__all__ = ["attach_journey_receipt", "journey_receipt"]

_OMITTED_DETAIL = (
    "The build state could not be read, so the ladder cannot say where "
    "you are. Run: corpus-kb doctor."
)
_OMITTED_FIX = "corpus-kb doctor"
_OMITTED_DOC = "docs/GETTING-STARTED.md"


def _conn_str(config: dict[str, object]) -> str:
    """The DSN the doctor uses: env override wins, config falls back."""
    db = config.get("database")
    db_cfg = db if isinstance(db, dict) else {}
    raw = os.environ.get("CORPUS_KB_DATABASE_URL", "") or str(db_cfg.get("connection_string", ""))
    return raw


async def _state(conn_str: str, backend: str) -> Any:
    """The probed build state, or ``None`` on any read failure."""
    try:
        return await read_build_state(conn_str, backend)
    except Exception:
        return None


async def journey_receipt(
    config: dict[str, object],
    register: MethodRegister,
    *,
    route_degraded: bool,
) -> list[dict[str, object]]:
    """The ladder rows for this route answer; never raises, never empty.

    A successful state read rides the doctor's own matrix. A failed read
    (storage down, missing tables) answers one honest ``skipped`` row —
    the route must not stall and must not guess.
    """
    backend = resolved_backend(config)
    conn_str = _conn_str(config)
    state = None
    if conn_str:
        state = await _state(conn_str, backend)
    if state is None:
        return [
            {
                "name": "journey",
                "status": STATUS_SKIPPED,
                "detail": _OMITTED_DETAIL,
                "fix": _OMITTED_FIX,
                "doc": _OMITTED_DOC,
                "embedding_dimensions": None,
            }
        ]
    emb = config.get("embedding")
    emb_cfg = emb if isinstance(emb, dict) else {}
    provider = str(emb_cfg.get("provider") or "ollama")
    # The ollama provider's route already probed Ollama: the question
    # embed answered when the route is not degraded, and failed when it
    # is. Another provider (pgml) served the embeds, so the route never
    # touched Ollama — the honest default there is "not probed" (the
    # same no-guess rule the doctor applies to an unprobed pgml).
    ollama_ok = not route_degraded if provider == "ollama" else False
    checks = build_journey_checks(register, state, ollama_ok)
    return [dict(asdict(check)) for check in checks]


async def attach_journey_receipt(
    envelope: dict[str, object],
    config: dict[str, object],
    register: MethodRegister,
    *,
    route_degraded: bool,
) -> None:
    """Set ``envelope["journey"]``; the route handler calls this last."""
    envelope["journey"] = await journey_receipt(config, register, route_degraded=route_degraded)
