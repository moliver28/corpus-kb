"""``CodebookError`` maps to the 400 triple (issue #534 D3b).

Codebook validation raises ``CodebookError(ValueError)``; the route
envelope used to fall through to the 500 default because the exact
class name had no ``ERROR_MAP`` row. Own file because
test_error_taxonomy.py sits at its size-ratchet ceiling.
"""

from __future__ import annotations

import json

from corpus_kb.api._body import error_response
from corpus_kb.coding.codebook import CodebookError
from corpus_kb.errors import ERROR_MAP, error_status


def test_codebook_error_maps_to_400() -> None:
    """A bad codebook payload is caller input: the triple is the 400 one."""
    assert ERROR_MAP["CodebookError"] == (400, -32602, 1)
    assert error_status("CodebookError") == 400


def test_codebook_error_response_is_400_not_500() -> None:
    """The route envelope answers 400 with the taxonomy name for a CodebookError."""
    response = error_response(CodebookError("Codebook must be a dictionary"))
    assert response.status_code == 400
    body = json.loads(bytes(response.body))
    assert body["error_type"] == "CodebookError"
    assert body["error"] == "Codebook must be a dictionary"
