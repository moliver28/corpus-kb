"""The model-runtime trial: the keep-alive evidence row (issue #810).

One measured question: does holding this model's lane warm beat paying
its cold reload? The trial times a cold reload directly — unload the
model (``keep_alive=0``), then time the next embed — and reads the
resident size from ``/api/ps`` while the lane is deliberately held.
The pure rule that turns this row into a binding lives beside the other
resolvers in ``bindings.py`` (D6: rule, not IO).

The trial runs ONLY when the caller names a serving host and model
(the setup probe passes the embedding config); it skips honestly
otherwise, and it leaves the lane unloaded — the machine ends the run
exactly as it started. Heavy imports load inside the functions (the
house lazy-import pattern); a missing daemon or client is an honest
skip, never a probe failure.
"""

from __future__ import annotations

import time
from typing import Any

from corpus_kb._setup.probe.writers import READY_MS_EDGES, skip, stable_band

#: Hold the lane only long enough to read its resident size.
HOLD_KEEP_ALIVE = "1m"

#: One embed call bound (a cold load on the backend can take seconds).
CALL_TIMEOUT_SECONDS = 90.0

#: The probe text is tiny; the cost is the model load, not the tokens.
_PROBE_TEXTS = ["probe"]

#: Candidate keep-alive window the winning rule records (a rule constant,
#: like the scan trial's 2x gate; the DECISION stays machine-relative).
TRIAL_HORIZON = "30m"


def keep_alive_trial(host: str | None, model: str | None, reps: int = 2) -> dict[str, Any]:
    """The keep-alive evidence row, or an honest skip when unmeasurable."""
    if not host or not model:
        return skip("No serving model named; pass the embedding model to measure the lane.")
    try:
        from ollama import Client
    except ImportError:
        return skip("The ollama client is not installed.")
    client = Client(host=host, timeout=CALL_TIMEOUT_SECONDS)
    try:
        if not _model_listed(client, model):
            return skip(f"The serving backend at {host} does not list {model}.")
        resident_bytes = _resident_size(client, model)
        samples: list[float] = []
        for _ in range(max(reps, 1)):
            _embed(client, model, keep_alive="0")
            started = time.perf_counter()
            _embed(client, model, keep_alive="0")
            samples.append((time.perf_counter() - started) * 1000.0)
    except Exception as exc:
        return skip(f"The model lane did not answer: {type(exc).__name__}: {exc}")
    ordered = sorted(samples)
    row: dict[str, Any] = {
        "status": "measured",
        "re_ready_ms_p50": round(ordered[len(ordered) // 2], 1),
        "re_ready_ms_band": stable_band(samples, READY_MS_EDGES),
        "horizon": TRIAL_HORIZON,
    }
    if resident_bytes is not None:
        row["resident_bytes"] = resident_bytes
    return row


def _model_listed(client: Any, model: str) -> bool:
    """True when the serving backend lists the model tag."""
    response = client.list()
    models = getattr(response, "models", None)
    if models is None and isinstance(response, dict):
        models = response.get("models")
    for row in models or []:
        tag = getattr(row, "model", None) or getattr(row, "name", None)
        if tag is None and isinstance(row, dict):
            tag = row.get("model") or row.get("name")
        if tag == model:
            return True
    return False


def _resident_size(client: Any, model: str) -> int | None:
    """The model's resident size from ``/api/ps`` while the lane is held.

    Holds the lane for one window, reads the size, then returns (the
    caller's next unload restores the idle state). ``None`` when the
    backend answers without the model loaded or without sizes.
    """
    _embed(client, model, keep_alive=HOLD_KEEP_ALIVE)
    response = client.ps()
    models = getattr(response, "models", None)
    if models is None and isinstance(response, dict):
        models = response.get("models")
    for row in models or []:
        tag = getattr(row, "model", None) or getattr(row, "name", None)
        if tag is None and isinstance(row, dict):
            tag = row.get("model") or row.get("name")
        if tag == model:
            size = getattr(row, "size", None)
            if size is None and isinstance(row, dict):
                size = row.get("size")
            return int(size) if isinstance(size, int) else None
    return None


def _embed(client: Any, model: str, keep_alive: str) -> None:
    """One tiny embed with the given keep-alive (the state lever)."""
    client.embed(model=model, input=_PROBE_TEXTS, keep_alive=keep_alive)
