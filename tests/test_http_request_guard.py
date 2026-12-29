"""HTTP request guard regressions (RED-A-04): JSON media type + origin proof.

A cross-origin HTML form is a CORS-simple request: it can send ``text/plain``
or form encoding without a preflight. Mutating POST routes therefore require
``application/json`` (415 otherwise) and a same-origin or local dev UI
``Origin`` / non-cross-site ``Sec-Fetch-Site`` header (403 otherwise).
"""

from __future__ import annotations

from typing import Any

import pytest
from starlette.testclient import TestClient

from corpus_kb.api.http import create_http_app


def _stub_demo_load(monkeypatch: pytest.MonkeyPatch) -> None:
    import corpus_kb.api.research_http as research_http
    import corpus_kb.demo_kb as demo_kb

    async def stub(config: object, pool: object) -> dict[str, Any]:
        del config, pool
        return {"status": "success", "ingested": ["welcome.md"], "skipped": []}

    monkeypatch.setattr(demo_kb, "load_demo_kb", stub)
    monkeypatch.setattr(research_http, "_pool", object())


def test_plain_text_post_is_refused_with_415() -> None:
    client = TestClient(create_http_app())
    response = client.post(
        "/api/tags",
        content='{"name":"csrf-demo"}',
        headers={"Content-Type": "text/plain"},
    )
    assert response.status_code == 415
    body = response.json()
    assert body["status"] == "error"
    assert body["error_type"] == "unsupported_media_type"


def test_evil_origin_form_post_is_refused() -> None:
    client = TestClient(create_http_app())
    response = client.post(
        "/api/tags",
        content='{"name":"csrf-demo"}',
        headers={
            "Origin": "http://evil.example",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert response.status_code in (403, 415)
    assert response.json()["status"] == "error"


def test_evil_origin_json_post_is_refused_with_403() -> None:
    client = TestClient(create_http_app())
    response = client.post(
        "/api/tags",
        json={"name": "csrf-demo"},
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
    body = response.json()
    assert body["status"] == "error"
    assert body["error_type"] == "forbidden"


def test_cross_site_fetch_metadata_is_refused_with_403() -> None:
    client = TestClient(create_http_app())
    response = client.post(
        "/api/tags",
        json={"name": "csrf-demo"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403
    assert response.json()["error_type"] == "forbidden"


def test_allowed_dev_origin_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_demo_load(monkeypatch)
    client = TestClient(create_http_app())
    response = client.post(
        "/api/demo/load",
        json={},
        headers={"Origin": "http://localhost:3000"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "success"


def test_same_origin_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_demo_load(monkeypatch)
    client = TestClient(create_http_app(), base_url="http://localhost:8010")
    response = client.post(
        "/api/demo/load",
        json={},
        headers={"Origin": "http://localhost:8010"},
    )
    assert response.status_code == 200


def test_non_browser_client_without_origin_still_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_demo_load(monkeypatch)
    client = TestClient(create_http_app())
    response = client.post("/api/demo/load")
    assert response.status_code == 200


def test_multipart_upload_from_evil_origin_is_refused_with_403() -> None:
    pytest.importorskip("python_multipart")
    client = TestClient(create_http_app())
    response = client.post(
        "/api/ingest/upload",
        files={"file": ("notes.md", b"# hello", "text/markdown")},
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403


def test_evil_origin_delete_is_refused_with_403() -> None:
    client = TestClient(create_http_app())
    response = client.delete(
        "/api/documents/00000000-0000-0000-0000-000000000001",
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
