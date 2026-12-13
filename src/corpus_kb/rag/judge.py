"""Claim decomposition + entailment judge for groundedness verification.

Mirrors OllamaEmbedder's structure and degrade-on-failure contract using
Ollama's .chat() (confirmed available). The judge never raises into a
caller: any failure yields an empty decomposition or an "unsupported"
verdict at 0.0 confidence, so verify_answer's abstain path is always safe.

The entailment seams come in two shapes with the same evidence rule
(ONLY the cited texts, no outside knowledge): :meth:`entail` labels one
claim per call, :meth:`entail_batch` labels many claims that share one
evidence slice in ONE call — the batching halves the judge's round
trips and input tokens on the ask path.

Model answers sometimes wrap the JSON in prose, a markdown fence, or a
<think> chat-template block; strict json.loads then fails ("Expecting
value" or "Extra data"). Every seam parses through :func:`_model_json`:
strict first, then ONE bounded salvage pass. A response that survives
neither parse logs "Judge response unparsable" with a short preview and
degrades. Verdict semantics never loosen.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, cast

import httpx
from ollama import Client, ResponseError

logger = logging.getLogger(__name__)

# Bound on every chat call (seconds), matching nli_client.NLI_TIMEOUT_SECONDS:
# the ollama client otherwise waits forever — a wedged server accepts TCP but
# never answers the POST (the 2026-10-09 pytest-suite hang). 120s covers a
# cold qwen3:4b load on CPU; slower than that must DEGRADE per the contract
# below, never hang.
JUDGE_TIMEOUT_SECONDS = 120.0

# The label vocabulary one entail verdict may use.
VALID_LABELS = frozenset({"entailed", "contradicted", "unsupported"})

# Salvage bounds: strip a <think> block (qwen3 chat template) and a
# markdown fence, then decode the FIRST JSON value. Nothing past that.
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_FENCED_JSON_RE = re.compile(r"```[A-Za-z0-9_-]*\s*(.*?)\s*```", re.DOTALL)
_FIRST_JSON_RE = re.compile(r"[\[{]")


class OllamaJudge:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        cfg = cast(dict[str, Any], (config or {}).get("judge", {}) or {})
        self.model = str(cfg.get("model", "qwen3:4b"))
        self.base_url = str(cfg.get("base_url", "http://localhost:11434"))
        self.max_claims = int(cfg.get("max_claims", 20))
        self._client = Client(host=self.base_url, timeout=JUDGE_TIMEOUT_SECONDS)
        self.seam_error: str | None = None  # W10: last failure; cleared per call; verify reads it

    def decompose(self, answer: str) -> list[str]:
        self.seam_error = None
        try:
            raw = self._client_chat(
                "Decompose the following answer into a JSON list of short atomic factual claims. "
                "Respond with ONLY a JSON array of strings.",
                answer,
            )
            claims = _model_json(raw)
            if claims is None:
                logger.warning("Judge response unparsable: %.200r", raw)
                return []
            if isinstance(claims, list):
                return [str(c) for c in claims][: self.max_claims]
            return []
        except (
            ConnectionError,
            OSError,
            # TransportError covers NetworkError AND TimeoutException AND
            # RemoteProtocolError (the wedged/disconnecting-server lesson
            # from nli_client: a sibling entry is not enough — use the
            # common parent so every transport failure degrades).
            httpx.TransportError,
            ResponseError,
            json.JSONDecodeError,
        ) as exc:
            # ResponseError covers "model not found" (chat model not pulled).
            logger.warning("Judge decompose unavailable: %s", exc)
            self.seam_error = str(exc)
            return []

    def entail(self, claim: str, cited_texts: list[str]) -> tuple[str, float]:
        evidence = "\n---\n".join(cited_texts)
        try:
            raw = self._client_chat(
                "Given ONLY the evidence below (no outside knowledge), label the claim as one of "
                "entailed, contradicted, or unsupported, and give a confidence 0-1. "
                'Respond with ONLY JSON: {"label": "...", "confidence": 0.0}.\n\n'
                f"Evidence:\n{evidence}",
                claim,
            )
            data = _model_json(raw)
            if data is None:
                logger.warning("Judge response unparsable: %.200r", raw)
                return "unsupported", 0.0
            return self._verdict(data if isinstance(data, dict) else None)
        except (
            ConnectionError,
            OSError,
            httpx.TransportError,
            ResponseError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            logger.warning("Judge entail unavailable: %s", exc)
            return "unsupported", 0.0

    def entail_batch(self, claims: list[str], cited_texts: list[str]) -> list[tuple[str, float]]:
        """Label many claims against one evidence slice in ONE chat call.

        Claims that share one evidence slice share one call, so a full
        ask costs a handful of round trips instead of one per claim. The
        response is a JSON list whose objects carry the claim number as
        "n". A claim with a missing or malformed entry degrades to
        ("unsupported", 0.0) — the same rule a failed single entail
        follows — and a transport or parse failure degrades the whole
        batch. Never raises.
        """
        evidence = "\n---\n".join(cited_texts)
        numbered = "\n".join(f"{index}. {claim}" for index, claim in enumerate(claims, 1))
        try:
            raw = self._client_chat(
                "Given ONLY the evidence below (no outside knowledge), label EACH numbered claim "
                "as one of entailed, contradicted, or unsupported, and give a confidence 0-1 "
                "for each. Respond with ONLY a JSON list, one object per claim: "
                '[{"n": 1, "label": "...", "confidence": 0.0}]. '
                'The "n" key is the claim number.\n\n'
                f"Evidence:\n{evidence}",
                f"Claims:\n{numbered}",
            )
            data = _model_json(raw)
            if data is None:
                logger.warning("Judge response unparsable: %.200r", raw)
                return [("unsupported", 0.0)] * len(claims)
            entries = _entries_by_claim(data, len(claims))
            return [self._verdict(entries.get(position)) for position in range(1, len(claims) + 1)]
        except (
            ConnectionError,
            OSError,
            httpx.TransportError,
            ResponseError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            logger.warning("Judge entail_batch unavailable: %s", exc)
            return [("unsupported", 0.0)] * len(claims)

    def _verdict(self, data: dict[str, object] | None) -> tuple[str, float]:
        """One parsed verdict; missing or malformed fields degrade to
        the unsupported/0.0 pair the caller can trust."""
        if not isinstance(data, dict) or not data:
            return "unsupported", 0.0
        label = str(data.get("label", "unsupported"))
        if label not in VALID_LABELS:
            label = "unsupported"
        raw = data.get("confidence", 0.0)
        if not isinstance(raw, (int, float, str)):
            return "unsupported", 0.0
        try:
            confidence = float(raw)
        except (TypeError, ValueError):
            return "unsupported", 0.0
        if not 0.0 <= confidence <= 1.0:
            confidence = 0.0
        return label, confidence

    def _client_chat(self, system: str, user: str) -> str:
        response = self._client.chat(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            options={"temperature": 0},
        )
        # ollama>=0.4 returns a ChatResponse object whose message carries
        # attributes; older dict-shaped responses stay supported.
        message = getattr(response, "message", None)
        if message is None and isinstance(response, dict):
            message = response.get("message")
        content = getattr(message, "content", None) if message is not None else None
        if content is None and isinstance(message, dict):
            content = message.get("content")
        return str(content) if content is not None else "[]"


def _model_json(raw: str) -> object | None:
    """Parse a model answer as JSON: strict first, then ONE salvage pass.

    Strict ``json.loads`` runs first, so clean answers parse exactly as
    before. The salvage pass removes a ``<think>`` block and a markdown
    fence, then decodes the FIRST JSON value and drops trailing prose.
    None means both parses failed: the caller logs and degrades, never
    guesses.
    """
    text = raw.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    stripped = _THINK_BLOCK_RE.sub(" ", text)
    if "<think>" in stripped:
        # An unterminated think block: keep only what follows the tag.
        stripped = stripped.rsplit("</think>", 1)[-1]
    fenced = _FENCED_JSON_RE.search(stripped)
    if fenced is not None:
        stripped = fenced.group(1)
    first = _FIRST_JSON_RE.search(stripped)
    if first is None:
        return None
    candidate = stripped[first.start() :]
    try:
        value, _end = json.JSONDecoder().raw_decode(candidate)
    except json.JSONDecodeError:
        return None
    return value


def _entries_by_claim(data: object, claim_count: int) -> dict[int, dict[str, object]]:
    """Index one batch response by claim number; junk entries are dropped.

    A number is the int 1..claim_count (a digit string is accepted, since
    models often quote JSON numbers); out-of-range numbers and entries
    without a usable number are ignored, and their claims degrade.
    """
    entries: dict[int, dict[str, object]] = {}
    if not isinstance(data, list):
        return entries
    for entry in data:
        if not isinstance(entry, dict):
            continue
        number = entry.get("n")
        if isinstance(number, bool):
            continue
        if isinstance(number, int) and 1 <= number <= claim_count:
            entries[number] = entry
        elif isinstance(number, str) and number.strip().isdigit():
            position = int(number.strip())
            if 1 <= position <= claim_count:
                entries[position] = entry
    return entries
