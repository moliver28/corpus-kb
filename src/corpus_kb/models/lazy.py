"""The first-use lazy provision hook (perf program W1-d, owner amendment 5).

A default-enabled feature whose model is missing CAN self-provision on
first use, but only where the owner opted in: the shipped default
(``installer.ml_pull: false``) never downloads — the note names the
commands instead. The hook runs ONCE per process per target, degrades
honestly offline (a status note, no crash), and the caller records the
note in its own stats. The download resumes through the provider cache;
integrity is the provider digest.
"""

from __future__ import annotations

import importlib
from typing import ClassVar


class LazyProvision:
    """One process-wide attempt per target, then an honest offline note."""

    _attempted: ClassVar[set[str]] = set()

    @classmethod
    async def ensure(cls, target: str) -> tuple[bool, str]:
        """Try to provision ``target`` once: (provisioned, note)."""
        if target in cls._attempted:
            return False, (
                f"{target} is missing and the automatic pull already ran"
                " once this process. Install it with:"
                " corpus-kb models pull " + target
            )
        cls._attempted.add(target)
        from corpus_kb.models.ops import pull_model

        status, _provider, note = await pull_model(target)
        return status == "success", note


async def ensure_once(target: str) -> tuple[bool, str]:
    """Module-level alias for :meth:`LazyProvision.ensure`."""
    return await LazyProvision.ensure(target)


async def ml_provision_note(config: dict[str, object]) -> str:
    """The first-use provision attempt behind the ml extraction backend.

    Called from the extraction fallback chain when the ml rung raises an
    ImportError (the [ml] packages are absent). Honors the owner switch:
    ``installer.ml_pull: false`` (the default) downloads nothing and the
    note names the commands; ``true`` makes ONE process-wide attempt that
    installs the [ml] extra and pulls the GLiNER weights, so the next
    ingest loads them. Either way this pass falls back and the note
    records what happened.
    """
    installer = config.get("installer")
    ml_pull = isinstance(installer, dict) and bool(installer.get("ml_pull", False))
    if not ml_pull:
        return (
            "the ml backend is missing its packages; nothing downloaded"
            " (installer.ml_pull is false). Run: corpus-kb models pull ml,"
            " then: corpus-kb models pull gliner"
        )
    extra_ok, extra_note = await ensure_once("ml")
    if extra_ok:
        # pip landed new distributions mid-process; refresh the finders
        # immediately so both gliner and the next ingest see them even on a
        # partial success.
        importlib.invalidate_caches()
    weights_ok, weights_note = await ensure_once("gliner")
    if extra_ok and weights_ok:
        return "the ml packages and weights provisioned; the next ingest extracts with them"
    return f"the ml self-provision did not finish: {extra_note} {weights_note}"


def reset_attempts() -> None:
    """Test seam: clear the once-per-process memory."""
    LazyProvision._attempted.clear()


__all__ = ["LazyProvision", "ensure_once", "ml_provision_note", "reset_attempts"]
