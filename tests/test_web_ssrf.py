"""SSRF denylist regressions (RED-A-02): legacy IPv4 forms and DNS results.

Every host form that denotes a private/loopback address is refused before a
request reaches the transport, including on each redirect hop. DNS names
are resolved through ``getaddrinfo`` and refused when ANY address is private.
"""

from __future__ import annotations

import socket
from typing import Any

import httpx
import pytest

from corpus_kb.web.fetch import WebFetchConfig, WebFetchError, _is_private_host, fetch_page
from corpus_kb.web.ssrf import is_private_host

LEGACY_PRIVATE_HOSTS = [
    "127.0.0.1",
    "127.1",
    "127.0.1",
    "127.000.000.001",
    "0x7f.0.0.1",
    "0x7f000001",
    "017700000001",
    "2130706433",
    "::ffff:127.0.0.1",
    "localhost",
]


@pytest.mark.parametrize("host", LEGACY_PRIVATE_HOSTS)
def test_legacy_ipv4_forms_are_private_hosts(host: str) -> None:
    assert is_private_host(host) is True, host
    assert _is_private_host(host) is True, host


@pytest.mark.parametrize("host", LEGACY_PRIVATE_HOSTS)
async def test_fetch_page_blocks_every_legacy_form(host: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"transport reached for blocked host: {request.url}")

    netloc = f"[{host}]" if ":" in host else host
    with pytest.raises(WebFetchError, match="private-address-blocked"):
        await fetch_page(
            f"http://{netloc}:18999/",
            WebFetchConfig(respect_robots=False),
            httpx.MockTransport(handler),
        )


def test_dns_name_resolving_to_loopback_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.getaddrinfo

    def fake(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "internal.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert is_private_host("internal.example") is True


def test_any_private_dns_result_blocks_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(host: str, port: Any) -> list[tuple[Any, ...]]:
        del host, port
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert is_private_host("mixed.example") is True


async def test_fetch_page_blocks_dns_name_resolving_privately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = socket.getaddrinfo

    def fake(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "internal.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"transport reached for blocked host: {request.url}")

    with pytest.raises(WebFetchError, match="private-address-blocked"):
        await fetch_page(
            "http://internal.example/secret",
            WebFetchConfig(respect_robots=False),
            httpx.MockTransport(handler),
        )


async def test_redirect_hop_to_legacy_form_is_blocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "http://public.test/redirect":
            return httpx.Response(302, headers={"Location": "http://127.1:18999/"})
        raise AssertionError(f"transport reached for blocked hop: {request.url}")

    with pytest.raises(WebFetchError, match=r"private-address-blocked: 127\.1"):
        await fetch_page(
            "http://public.test/redirect",
            WebFetchConfig(respect_robots=False),
            httpx.MockTransport(handler),
        )


def test_public_hosts_stay_allowed() -> None:
    assert is_private_host("8.8.8.8") is False
    assert is_private_host("2001:4860:4860::8888") is False
    assert is_private_host("::ffff:8.8.8.8") is False
