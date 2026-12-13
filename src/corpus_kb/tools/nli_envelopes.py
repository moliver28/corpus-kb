"""The NLI ops' honest envelope builders (moved from nli_tools, W10 split).

``nli_classify`` and ``contradictions_screen`` share the unavailable
and empty shapes; the uxr emotion op rides the same contract keys, so
the builders live here: one definition, two importers. The reasons are
the envelope's own text; the W10 handoff attaches on top without
touching them.
"""

from __future__ import annotations

from ..coding.uncertainty.nli_client import NLI_MODEL

__all__ = ["_empty_classify", "_unavailable"]

_NO_CORPUS_REASON = "the tenant has no embedded chunks."
_NO_CORPUS_REMEDY = (
    "Ingest documents with embeddings first (corpus-kb research ingest), then retry."
)
_NO_TARGETS_REASON = "none of the requested chunk ids have stored vectors."
_NO_TARGETS_REMEDY = "List chunk ids that exist in this tenant, then retry."
_TOO_FEW_REASON = "fewer than two embedded chunks; no pairs to compare."
_TOO_FEW_REMEDY = "Ingest more documents, then retry."
_UNREACHABLE_REASON = "the NLI model is unreachable (transport failure)."
_UNREACHABLE_REMEDY = "Start Ollama and pull the NLI model, then retry."
_UNUSABLE_REASON = "the NLI model replied without a usable verdict word."
_UNUSABLE_REMEDY = "Check the NLI model and its Ollama version, then retry."
# Appended to the unavailable remedy when the DEFAULT model was used:
# the tag is environment-dependent, the override is one keyword away.
_DEFAULT_MODEL_HINT = ' Pass model="qwen3:4b" (or pull the qwen3 tag), then retry.'


def _unavailable(kind: str, rows_key: str, model: str) -> dict[str, object]:
    """The honest unavailable envelope (reason + remedy, zero rows).

    On the default model the remedy names the override keyword, so a
    missing tag on one machine never dead-ends the operator.
    """
    if kind == "unusable":
        reason, remedy = _UNUSABLE_REASON, _UNUSABLE_REMEDY
    else:
        reason, remedy = _UNREACHABLE_REASON, _UNREACHABLE_REMEDY
    if model == NLI_MODEL:
        remedy += _DEFAULT_MODEL_HINT
    return {
        "status": "unavailable",
        "reason": reason,
        "remedy": remedy,
        rows_key: [],
        "model": model,
        "screened_count": 0,
    }


def _empty_classify(reason: str, remedy: str, screened: int, model: str) -> dict[str, object]:
    """The honest no-data envelope on the nli_classify contract keys."""
    return {
        "status": "empty",
        "reason": reason,
        "remedy": remedy,
        "predictions": [],
        "model": model,
        "screened_count": screened,
    }
