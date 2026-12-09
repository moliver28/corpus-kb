"""Google Slides ingest (#336): detection, refusal, export, and wiring.

All HTTP runs through ``httpx.MockTransport`` with recorded-fixture
responses; no test touches the network. The refusal row for the unset
``ingestion.google_slides.service_account_file`` leaf lives in
tests/test_backend_gates.py per the lane brief; the config-parsing and
pipeline-wiring tests live here.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from corpus_kb.errors import ConfigError
from corpus_kb.web.google_slides import (
    GoogleSlidesSettings,
    deck_id_from_url,
    fetch_slides_pptx,
    is_google_slides_url,
    slides_settings,
)


def test_detects_deck_urls() -> None:
    assert is_google_slides_url(DECK_URL)
    assert deck_id_from_url(DECK_URL) == "DECK123"
    assert deck_id_from_url(DECK_URL_ALT) == "DECK456"


def test_ignores_non_slides_urls() -> None:
    assert not is_google_slides_url("https://example.com/presentation/d/X/edit")
    assert deck_id_from_url("https://docs.google.com/document/d/X/edit") is None


DECK_URL = "https://docs.google.com/presentation/d/DECK123/edit#slide=id.p"
DECK_URL_ALT = "https://docs.google.com/presentation/d/e/DECK456/pub"

PPTX_BYTES = b"PK\x03\x04 recorded-fixture deck bytes for the export test" * 8


def _sa_fixture(tmp_path: Path) -> Path:
    """Write the service-account JSON fixture (a generated throwaway key)."""
    sa_file = tmp_path / "google_slides_service_account.json"
    if not sa_file.exists():
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        payload = {
            "type": "service_account",
            "client_email": "slides-bot@parity.iam.gserviceaccount.com",
            "private_key": pem,
        }
        sa_file.write_text(json.dumps(payload), encoding="utf-8")
    return sa_file


def test_settings_reader_defaults() -> None:
    settings = slides_settings({})
    assert settings.service_account_file is None
    settings = slides_settings({"ingestion": {"google_slides": {"service_account_file": "s.json"}}})
    assert settings.service_account_file == "s.json"


def test_unset_service_account_refuses_before_network() -> None:
    with pytest.raises(ConfigError, match="service_account_file"):
        asyncio.run(fetch_slides_pptx(DECK_URL, slides_settings({})))


def _mock_transport(token_seen: list[str], calls: list[str]):
    """Recorded two-leg transport: token exchange then deck export."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "oauth2.googleapis.com":
            # The token leg: a real JWT assertion must ride the POST.
            body = request.read().decode("utf-8")
            assert "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer" in body
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        if request.url.path.endswith("/export"):
            assert request.headers["Authorization"] == "Bearer tok-1"
            token_seen.append("used")
            return httpx.Response(200, content=PPTX_BYTES)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_export_writes_temp_pptx_file(tmp_path: Path) -> None:
    calls: list[str] = []
    used: list[str] = []
    path = await fetch_slides_pptx(
        DECK_URL,
        GoogleSlidesSettings(
            service_account_file=str(_sa_fixture(tmp_path)),
        ),
        transport=_mock_transport(used, calls),
    )
    try:
        assert Path(path).suffix == ".pptx"
        assert Path(path).read_bytes() == PPTX_BYTES
        assert any("oauth2.googleapis.com" in call for call in calls)
        assert any("/drive/v3/files/DECK123/export" in call for call in calls)
        assert used == ["used"]
    finally:
        Path(path).unlink()


@pytest.mark.asyncio
async def test_ingest_url_routes_deck_to_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Slides branch feeds run_pipeline(is_file=True, source_type pptx)."""
    from corpus_kb.tools import ingest_url_tools

    captured: dict[str, object] = {}
    temp_paths: list[str] = []

    async def fake_fetch(url, settings, transport=None):
        return "/tmp/fake-deck.pptx"

    async def fake_run_pipeline(text, source_type, path, config, pool, tenant_id, **kwargs):
        captured["source_type"] = source_type
        captured["is_file"] = kwargs.get("is_file")
        captured["path"] = path
        temp_paths.append(path)
        return {"status": "success", "chunk_count": 3}

    monkeypatch.setattr(ingest_url_tools, "fetch_slides_pptx", fake_fetch)
    monkeypatch.setattr(ingest_url_tools, "run_pipeline", fake_run_pipeline)
    envelope = await ingest_url_tools.ingest_url(
        DECK_URL,
        pg_pool=None,
        config={"ingestion": {"google_slides": {"service_account_file": "sa.json"}}},
    )
    assert envelope["status"] == "success"
    assert envelope["total_documents"] == 1
    page = envelope["pages"][0]
    assert page["chunk_count"] == 3
    assert captured["source_type"] == "pptx"
    assert captured["is_file"] is True
    assert captured["path"] == "/tmp/fake-deck.pptx"


@pytest.mark.asyncio
async def test_ingest_url_refuses_unconfigured_deck(monkeypatch: pytest.MonkeyPatch) -> None:
    """The unset service account answers the typed config refusal."""
    from corpus_kb.tools import ingest_url_tools

    with pytest.raises(ConfigError, match="service_account_file"):
        await ingest_url_tools.ingest_url(DECK_URL, pg_pool=None, config={})
