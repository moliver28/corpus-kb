"""SSRF host denylist for web fetching.

A host is refused when it denotes a private, loopback, link-local,
unspecified, multicast, or reserved address. Literal IPv6 values, IPv4-mapped
IPv6 values, and every legacy IPv4 spelling (``127.1``, ``0x7f.0.0.1``,
``017700000001``, ``2130706433``) classify as the address they denote. DNS
names resolve through ``getaddrinfo`` and are refused when ANY returned
address is blocked.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import TypeAlias

_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "0.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fe80::/10",
        "fc00::/7",
    )
)

IPAddress: TypeAlias = "ipaddress.IPv4Address | ipaddress.IPv6Address"


def _is_blocked_address(address: IPAddress) -> bool:
    """True for every address family/class the SSRF denylist covers."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if any(address in network for network in _PRIVATE_NETWORKS):
        return True
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or address.is_reserved
    )


def _parse_ip(text: str) -> IPAddress | None:
    """Parse one address string; scoped IPv6 (``fe80::1%lo0``) drops its zone."""
    candidate = text.strip().strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _legacy_ipv4(candidate: str) -> ipaddress.IPv4Address | None:
    """Parse legacy IPv4 forms (``inet_aton`` accepts every shorthand)."""
    try:
        packed = socket.inet_aton(candidate)
    except (OSError, ValueError):
        return None
    return ipaddress.IPv4Address(packed)


def _resolved_addresses(candidate: str) -> list[IPAddress]:
    """Every address ``getaddrinfo`` resolves for a host; [] when it fails."""
    try:
        infos = socket.getaddrinfo(candidate, None)
    except (OSError, UnicodeError, ValueError):
        return []
    addresses: list[IPAddress] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        parsed = _parse_ip(str(sockaddr[0]))
        if parsed is not None:
            addresses.append(parsed)
    return addresses


def is_private_host(host: str | None) -> bool:
    """SSRF denylist test over literals, legacy forms, and resolved DNS."""
    if not host:
        return False
    candidate = host.strip().strip("[]").lower().rstrip(".")
    if not candidate:
        return False
    literal = _parse_ip(candidate)
    if literal is not None:
        return _is_blocked_address(literal)
    legacy = _legacy_ipv4(candidate)
    if legacy is not None:
        return _is_blocked_address(legacy)
    return any(_is_blocked_address(address) for address in _resolved_addresses(candidate))


__all__ = ["is_private_host"]
