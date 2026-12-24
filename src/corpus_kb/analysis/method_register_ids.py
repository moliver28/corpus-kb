"""The shared method-id ledger for the register family.

One home for ``EXPECTED_IDS`` so the model validator, the loader, and
the dataflow checks read ONE count — the upper bound stays data-driven,
never a second hard-coded total.

Repo rows use the zero-padded ids ``01`` to ``33``. Plugin rows use a
namespaced id ``<namespace>:<NN>`` (for example ``acme:01``) so they can
never collide with the repo ledger. Both shapes stay zero-padded and
two-digit so the dataflow ``after`` links and graph checks keep one
meaning.
"""

from __future__ import annotations

import re

EXPECTED_IDS = frozenset(f"{index:02d}" for index in range(1, 34))
EXPECTED_MAX_ID = max(int(value) for value in EXPECTED_IDS)

_REPO_ID_SHAPE = re.compile(r"[0-9]{2}")
_PLUGIN_ID_SHAPE = re.compile(r"[a-z][a-z0-9-]*:[0-9]{2}")


def is_repo_id(value: str) -> bool:
    """True for a zero-padded repo row id from ``01`` to ``33``."""
    return bool(_REPO_ID_SHAPE.fullmatch(value)) and 1 <= int(value) <= EXPECTED_MAX_ID


def is_plugin_id(value: str) -> bool:
    """True for a namespaced plugin row id with a zero-padded ordinal 01-99."""
    if not _PLUGIN_ID_SHAPE.fullmatch(value):
        return False
    _, ordinal = value.split(":", 1)
    return 1 <= int(ordinal) <= 99


def is_method_id(value: str) -> bool:
    """True when the value is a valid repo or plugin method id."""
    return is_repo_id(value) or is_plugin_id(value)
