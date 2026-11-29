"""The first-use lazy provision hook (perf program W1-d, owner amendment 5).

A default-enabled feature whose model is missing self-provisions on
first use — never hand-installed. The hook runs ONCE per process per
target, degrades honestly offline (a status note, no crash), and the
caller records the note in its own stats. The download resumes through
the provider cache; integrity is the provider digest.
"""

from __future__ import annotations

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


def reset_attempts() -> None:
    """Test seam: clear the once-per-process memory."""
    LazyProvision._attempted.clear()


__all__ = ["LazyProvision", "ensure_once", "reset_attempts"]
