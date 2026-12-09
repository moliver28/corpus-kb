"""The agent handoff contract (degraded program W10).

When one op's generate step is dead, the op's honest envelope also
carries a ``handoff`` block: the exact units the caller can judge
itself, and the op that accepts that work. The five-key shape is
design-authored (W10-2) and pinned:

    {"operation": <op name>, "reason": <dead-step reason>,
     "items": [<item> ...], "overflow": <count sentence>,
     "submit": <op/path that accepts the result>}

The key rides the dead-step envelope only; success and empty envelopes
stay byte-identical. The engine never counts agent-submitted work as
engine output (W10-4): receipts live on the submit op.

Submit-path reality (W10-3), recorded so the tree and the design
agree: exactly ONE submit target owns a store write —
``conflicts_resolve``, whose ``resolved_by`` column predates this wave
and persists verbatim on all four surfaces (MCP/CLI/HTTP/socket). The
other eight ops' handoffs submit to the op itself (a re-run path); no
store accepts their artifacts, so there is no column to adopt. The
agent:<name> convention therefore rides the conflicts items'
``resolved_by_hint`` field, and the registry pin
(``tests/test_handoff.py::test_handoff_family_registration``) gates
that the submit op's catalogue row keeps the ``resolved_by`` param.
"""

from __future__ import annotations

from collections.abc import Iterable

__all__ = [
    "AGENT_RESOLVED_BY_PREFIX",
    "HANDOFF_ENVELOPE_KEY",
    "HANDOFF_ITEM_CAP",
    "HANDOFF_VALUE_KEYS",
    "attach_handoff",
    "build_handoff",
    "overflow_sentence",
]

# The envelope key the block rides under. One definition; the
# envelopes.py registry derives HANDOFF_KEYS from it, and the
# attach seam writes it, so the pin and the writers cannot drift.
HANDOFF_ENVELOPE_KEY = "handoff"

# W10-3: an agent finalizing engine work through a submit op records
# ``resolved_by=agent:<name>``. See the module docstring for where the
# convention actually lands.
AGENT_RESOLVED_BY_PREFIX = "agent:"

# W10-2: the items list stays bounded; the overflow sentence names the
# remainder honestly.
HANDOFF_ITEM_CAP = 50

# The pinned five-key value shape (W10-2). No key may be added or
# dropped without a design amendment.
HANDOFF_VALUE_KEYS = frozenset({"operation", "reason", "items", "overflow", "submit"})


def overflow_sentence(count: int) -> str:
    """The honest count sentence for one items list."""
    if count > HANDOFF_ITEM_CAP:
        hidden = count - HANDOFF_ITEM_CAP
        return (
            f"The list shows the first {HANDOFF_ITEM_CAP} of {count} items. "
            f"{hidden} more are not shown."
        )
    if count == 1:
        return "The one item is shown."
    return f"All {count} items are shown."


def build_handoff(
    operation: str,
    reason: str,
    items: Iterable[object],
    submit: str,
) -> dict[str, object]:
    """Build the pinned five-key handoff block for one dead-step envelope."""
    full = list(items)
    bounded = full[:HANDOFF_ITEM_CAP]
    return {
        "operation": operation,
        "reason": reason,
        "items": bounded,
        "overflow": overflow_sentence(len(full)),
        "submit": submit,
    }


def attach_handoff(
    envelope: dict[str, object],
    operation: str,
    items: Iterable[object],
    submit: str,
) -> dict[str, object]:
    """Attach the handoff to one honest envelope, keyed to its own reason.

    The envelope's status and keys are untouched (W10-4); the block rides
    the op's existing reason text, so the two never disagree.
    """
    envelope[HANDOFF_ENVELOPE_KEY] = build_handoff(
        operation, str(envelope.get("reason", "")), items, submit
    )
    return envelope
