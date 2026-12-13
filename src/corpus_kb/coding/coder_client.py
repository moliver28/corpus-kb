"""Live coder-model client: the one network call in the coding pipeline.

Split out of coder_window.py, which is otherwise pure text/data transforms
(contract text, window rendering, output types, validator, decision parser).
Keeping the network call here means coder_window.py imports nothing that can
touch a socket.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Bound on every generate call (seconds). Same contract as nli_client.py
# (commit 3e37bed): the ollama client otherwise waits forever — a wedged
# server accepts TCP but never answers the POST, which hangs the worker
# thread. 120s covers a cold qwen3:4b load on CPU; slower than that must
# DEGRADE ({"error": ...}) per the contract in call_ollama, never hang.
CODER_GENERATE_TIMEOUT_SECONDS = 120.0

# The shipped Ollama URL. Callers pass the configured ``llm.base_url``
# (W9b-3); this constant stays the last-resort function default.
DEFAULT_OLLAMA_URL = "http://localhost:11434"


def _generate(
    window: str,
    model: str,
    base_url: str,
    temperature: float = 0,
    seed: int | None = None,
) -> tuple[Any, Any]:
    """Blocking Ollama generate, returning (raw_text, logprobs).

    Runs on a worker thread (see call_ollama): the ollama client is fully
    synchronous, so calling it inline would stall the ASGI event loop for the
    whole generation and block every other in-flight request. The explicit
    client timeout is load-bearing (see CODER_GENERATE_TIMEOUT_SECONDS).
    ``temperature`` defaults to the greedy 0 — the U35 judgment-distribution
    sampling path is the only caller that raises it. ``seed`` rides the
    options only when given (T1 ``coding.judgment_seed``).

    The client comes from the F5(a) process pool: N calls reuse one client
    per base URL instead of building one per call.
    """
    from corpus_kb.ollama_pool import client_for

    options: dict[str, Any] = {"temperature": temperature}
    if seed is not None:
        options["seed"] = seed
    response = client_for(base_url, CODER_GENERATE_TIMEOUT_SECONDS).generate(
        model=model,
        prompt=window,
        stream=False,
        think=False,
        logprobs=True,
        top_logprobs=5,
        options=options,
    )
    raw = getattr(response, "response", None)
    logprobs = getattr(response, "logprobs", None)
    if isinstance(response, dict):
        raw = raw if raw is not None else response.get("response")
        logprobs = logprobs if logprobs is not None else response.get("logprobs")
    return raw, logprobs


async def call_ollama(
    window: str,
    model: str,
    base_url: str = DEFAULT_OLLAMA_URL,
    temperature: float = 0,
    seed: int | None = None,
) -> dict[str, Any]:
    """Live local-model call with native logprobs, off the event loop.

    No live call is ever made under test: dispatch_chunk tests inject `call_fn`,
    and the degrade paths below are covered with a monkeypatched ollama client.
    Request shape follows docs/coding/spike-logprobs.md; the response object is
    typed by the ollama client, so `.response` / `.logprobs` are read via getattr
    with a dict fallback. ``temperature`` defaults to greedy 0 (the historical
    request shape); dispatch_chunk's U35 judgment-distribution mean passes a
    sampling temperature for its extra draws. ``seed`` (T1) binds judgment_seed.

    Degrade contract (mirrors OllamaJudge in src/rag/judge.py): never raises into
    the caller. A transport failure or a non-JSON reply returns
    {"error": "..."} , which dispatch_chunk turns into a clean rejection instead
    of an exception escaping mid-dispatch.
    """
    from ollama import ResponseError

    try:
        raw, logprobs = await asyncio.to_thread(
            _generate, window, model, base_url, temperature, seed
        )

        parsed = json.loads(str(raw))
        if not isinstance(parsed, dict):
            raise json.JSONDecodeError("coder reply is not a JSON object", str(raw), 0)
    except (
        ConnectionError,
        OSError,
        httpx.NetworkError,
        httpx.TimeoutException,
        ResponseError,
        json.JSONDecodeError,
    ) as exc:
        logger.warning("Coder model call unavailable: %s", exc)
        return {"error": f"{type(exc).__name__}: {exc}"}

    parsed["logprobs"] = [
        lp if isinstance(lp, dict) else lp.model_dump() for lp in (logprobs or [])
    ] or None
    return parsed
