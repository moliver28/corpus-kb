"""Google Slides ingest (issue #336): Drive PPTX export -> pptx_structure.

``ingest_url`` detects ``docs.google.com/presentation`` URLs and routes
them here. A service account signs a JWT, exchanges it for an access
token, and the Drive API exports the deck as PPTX bytes. The bytes land
in a temp file whose .pptx name lets the EXISTING ``pptx_structure``
strategy win detection — no new parser, and no heavy client library:
``httpx`` carries both HTTP legs and ``google-auth`` signs the token
request. Audio/ASR is out of scope by owner decision.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from ..errors import ConfigError, DependencyMissingError
from .fetch import WebFetchError

if TYPE_CHECKING:
    import google.auth.crypt
    import google.auth.jwt

SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/presentations.readonly",
)
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_EXPORT_URL = "https://www.googleapis.com/drive/v3/files/{deck_id}/export"
_PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_DECK_ID = re.compile(r"/presentation/d(?:/e)?/([A-Za-z0-9_-]+)")
_MAX_BYTES = 5_242_880


def is_google_slides_url(url: str) -> bool:
    """True when the URL names a docs.google.com presentation deck."""
    parts = urlparse(url)
    return parts.scheme in ("http", "https") and parts.netloc == "docs.google.com"


def deck_id_from_url(url: str) -> str | None:
    """The deck id inside a docs.google.com presentation URL, else None."""
    match = _DECK_ID.search(urlparse(url).path)
    return match.group(1) if match else None


def _fix_hint() -> str:
    return (
        "Set ingestion.google_slides.service_account_file to the "
        "service-account JSON file path. Then retry."
    )


@dataclass(frozen=True)
class GoogleSlidesSettings:
    """The ``ingestion.google_slides`` config contract (one leaf today)."""

    service_account_file: str | None = None


def slides_settings(config: dict[str, object] | None) -> GoogleSlidesSettings:
    """Read ``ingestion.google_slides``; absent keys fall back to defaults."""
    ingestion = config.get("ingestion") if isinstance(config, dict) else None
    block = ingestion.get("google_slides") if isinstance(ingestion, dict) else None
    values = block if isinstance(block, dict) else {}
    raw = values.get("service_account_file")
    path = raw if isinstance(raw, str) and raw else None
    return GoogleSlidesSettings(service_account_file=path)


class GoogleSlidesFetchError(WebFetchError):
    """A Google Slides export failed for a stated reason (auth, access, HTTP)."""


def _load_signer(service_account_file: str) -> tuple[str, google.auth.crypt.RSASigner]:
    """Load the service-account JSON; return (client_email, JWT signer)."""
    try:
        import google.auth.crypt
    except ModuleNotFoundError as exc:
        raise DependencyMissingError(
            "Google Slides ingest needs the slides extra: pip install 'corpus-kb[slides]'.",
            remediation="Install the [slides] extra: pip install '.[slides]'. Then retry.",
        ) from exc
    info = json.loads(Path(service_account_file).read_text(encoding="utf-8"))
    email = info.get("client_email")
    if not isinstance(email, str) or not email:
        raise ConfigError(
            "The service-account file has no client_email. "
            "Use the JSON file your Google Cloud project issued."
        )
    signer = google.auth.crypt.RSASigner.from_service_account_file(service_account_file)
    return email, signer


def _mint_assertion(email: str, signer: google.auth.crypt.RSASigner) -> str:
    """Sign the one-use JWT assertion for the token exchange (RFC 7523)."""
    import google.auth.jwt

    issued = int(time.time())
    claims = {
        "iss": email,
        "scope": " ".join(SCOPES),
        "aud": _TOKEN_URL,
        "iat": issued,
        "exp": issued + 3600,
    }
    return str(google.auth.jwt.encode(signer, claims))


async def _exchange_token(assertion: str, transport: httpx.AsyncBaseTransport | None) -> str:
    """Swap the JWT assertion for an access token."""
    body = {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }
    try:
        async with httpx.AsyncClient(transport=transport, timeout=30) as client:
            response = await client.post(_TOKEN_URL, data=body)
    except httpx.HTTPError as exc:
        raise GoogleSlidesFetchError(f"network-error: {type(exc).__name__}") from exc
    if response.status_code != 200:
        raise GoogleSlidesFetchError(
            f"token exchange failed: HTTP {response.status_code}. Check the service-account key."
        )
    payload = response.json()
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise GoogleSlidesFetchError("The token exchange returned no access token.")
    return token


async def _export_deck(
    deck_id: str,
    token: str,
    descriptor: int,
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Stream the Drive PPTX export into the open temp fd; return the bytes."""
    url = _EXPORT_URL.format(deck_id=deck_id)
    headers = {"Authorization": f"Bearer {token}", "Accept": _PPTX_MIME}
    params = {"mimeType": _PPTX_MIME}
    written = 0
    try:
        async with (
            httpx.AsyncClient(transport=transport, timeout=120, follow_redirects=True) as client,
            client.stream("GET", url, headers=headers, params=params) as response,
        ):
            if response.status_code != 200:
                hint = (
                    "Share the deck with the service account email, or check the deck id."
                    if response.status_code in (403, 404)
                    else "Check the deck URL and the service account access."
                )
                raise GoogleSlidesFetchError(
                    f"deck export failed: HTTP {response.status_code}. {hint}"
                )
            with os.fdopen(descriptor, "wb") as sink:
                async for chunk in response.aiter_bytes():
                    written += len(chunk)
                    if written > _MAX_BYTES:
                        raise GoogleSlidesFetchError(
                            f"deck export exceeds the {_MAX_BYTES} byte cap."
                        )
                    sink.write(chunk)
    except httpx.HTTPError as exc:
        raise GoogleSlidesFetchError(f"network-error: {type(exc).__name__}") from exc
    return written


async def fetch_slides_pptx(
    url: str,
    settings: GoogleSlidesSettings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Export one deck to a temp .pptx file and return its path.

    Raises :class:`ConfigError` when no service account is configured
    (the message carries the fix), and :class:`GoogleSlidesFetchError`
    for every transport or HTTP failure. The caller removes the temp
    file after the pipeline run.
    """
    deck_id = deck_id_from_url(url)
    if deck_id is None:
        raise GoogleSlidesFetchError(f"not a Google Slides deck URL: {url}")
    if not settings.service_account_file:
        raise ConfigError(f"Google Slides ingest is not configured. {_fix_hint()}")
    email, signer = _load_signer(settings.service_account_file)
    assertion = _mint_assertion(email, signer)
    token = await _exchange_token(assertion, transport)
    descriptor, path = tempfile.mkstemp(prefix="corpus-slides-", suffix=".pptx")
    try:
        written = await _export_deck(deck_id, token, descriptor, transport)
    except BaseException:
        # os.fdopen inside _export_deck owns the fd: it closes it on every
        # exit path, including this one.
        Path(path).unlink(missing_ok=True)
        raise
    if written == 0:
        Path(path).unlink(missing_ok=True)
        raise GoogleSlidesFetchError("The deck export returned no bytes.")
    return path
