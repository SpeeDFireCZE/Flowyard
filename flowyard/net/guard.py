# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound HTTP safety: host patterns, the SSRF guard and address pinning.

Host patterns (the internal hosts an admin lets HTTP Request call, design of runs, B6):

    example.com          exactly this host name, any port
    example.com:8443     this host name, only this port
    *.example.com        any subdomain (not example.com itself), any port
    *.example.com:443    any subdomain, only this port
    10.0.0.5, 10.0.0.5:8080, [fd00::5]:8080   an IP address (any / one port)
    10.20.0.0/16, fd00::/8                    a network (any port)

The SSRF guard (always on, B6) resolves the target host and refuses the request when any
address it resolves to is not a public unicast address: loopback, RFC 1918 private,
link-local (incl. 169.254.169.254), 100.64.0.0/10, unspecified, multicast, broadcast,
reserved/documentation ranges, fc00::/7, fe80::/10, and IPv6 forms that embed such an IPv4
address (IPv4-mapped ::ffff:a.b.c.d, IPv4-compatible ::a.b.c.d, 6to4 2002::/16, NAT64
64:ff9b::/96). Entries of the instance allow-list let chosen internal targets through.

Pinning: a `GuardScope` resolves each (host, port) once, checks every address and remembers
the address it approved. The `PinnedTransport` connects to exactly that address (the URL,
Host header, TLS SNI and certificate check keep the host name), so a DNS answer that
changes between check and connect (DNS rebinding) cannot swap the target.
"""
# Taken from the prototype (spike/flowyard_spike/engine/net_guard.py, same author) with its tests; the
# guard cannot be switched off any more (B6) and its allow-list comes from Settings → Runs.


from __future__ import annotations

import ipaddress
import re
import socket
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import httpcore
import httpx

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Resolver = Callable[[str, int], list[str]]

MAX_PATTERNS = 100
DEFAULT_PORTS = {"http": 80, "https": 443}

_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class HostPatternError(ValueError):
    pass


class BlockedTarget(Exception):
    """The request must not be sent (SSRF guard, unresolvable host)."""


# --- host patterns ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HostPattern:
    text: str  # normalized form, as stored
    name: str | None = None  # exact host name
    suffix: str | None = None  # "*.example.com" -> ".example.com"
    address: Address | None = None
    network: Network | None = None
    port: int | None = None

    def matches_name(self, host: str, port: int) -> bool:
        if self.port is not None and self.port != port:
            return False
        if self.name is not None:
            return host == self.name
        if self.suffix is not None:
            return host.endswith(self.suffix) and len(host) > len(self.suffix)
        literal = _ip_or_none(host)
        return literal is not None and self.matches_address(literal, port)

    def matches_address(self, address: Address, port: int) -> bool:
        if self.port is not None and self.port != port:
            return False
        address = _unmapped(address)
        if self.address is not None:
            return address == _unmapped(self.address)
        if self.network is not None:
            return address.version == self.network.version and address in self.network
        return False


def normalize_host(host: str) -> str:
    return host.strip().rstrip(".").lower()


def _ip_or_none(text: str) -> Address | None:
    """An IP literal (brackets and an IPv6 zone id like %eth0 or %25eth0 are ignored)."""
    text = text.strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _unmapped(address: Address) -> Address:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _parse_port(text: str, original: str) -> int:
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 65535:
        raise HostPatternError(f"{original!r}: invalid port")
    return int(text)


def _check_host_name(name: str, original: str) -> str:
    name = normalize_host(name)
    try:
        name = name.encode("idna").decode("ascii")  # bücher.de -> xn--bcher-kva.de
    except UnicodeError:
        raise HostPatternError(f"{original!r}: not a valid host name") from None
    if not name or len(name) > 253 or not all(_LABEL.match(label) for label in name.split(".")):
        raise HostPatternError(f"{original!r}: not a valid host name")
    return name


def parse_host_pattern(raw: Any) -> HostPattern:
    if not isinstance(raw, str):
        raise HostPatternError("host patterns must be text")
    original = raw
    text = raw.strip().lower()
    if not text or len(text) > 300:
        raise HostPatternError(f"{original!r}: empty or too long")
    if "://" in text or any(c.isspace() for c in text):
        raise HostPatternError(f"{original!r}: use host[:port] without scheme or path")
    if "/" in text:
        if not _looks_like_network(text):
            raise HostPatternError(f"{original!r}: use host[:port] without scheme or path")
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise HostPatternError(f"{original!r}: not a valid network") from None
        return HostPattern(text=str(network), network=network)
    port = None
    host = text
    if text.startswith("["):  # [v6] or [v6]:port
        end = text.find("]")
        if end < 0:
            raise HostPatternError(f"{original!r}: missing ']'")
        host, rest = text[1:end], text[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise HostPatternError(f"{original!r}: unexpected text after ']'")
            port = _parse_port(rest[1:], original)
        address = _ip_or_none(host)
        if not isinstance(address, ipaddress.IPv6Address):
            raise HostPatternError(f"{original!r}: not an IPv6 address")
        return HostPattern(text=_pattern_text(f"[{address}]", port), address=address, port=port)
    if text.count(":") > 1:  # bare IPv6 address without brackets (no port possible)
        address = _ip_or_none(text)
        if address is None:
            raise HostPatternError(f"{original!r}: not a valid IPv6 address (use [addr]:port)")
        return HostPattern(text=f"[{address}]", address=address)
    if ":" in text:
        host, port_text = text.rsplit(":", 1)
        port = _parse_port(port_text, original)
    address = _ip_or_none(host)
    if address is not None:
        return HostPattern(text=_pattern_text(str(address), port), address=address, port=port)
    if host.startswith("*."):
        suffix = _check_host_name(host[2:], original)
        return HostPattern(text=_pattern_text(f"*.{suffix}", port), suffix=f".{suffix}", port=port)
    if "*" in host:
        raise HostPatternError(f"{original!r}: '*' is only allowed as a leading '*.'")
    name = _check_host_name(host, original)
    return HostPattern(text=_pattern_text(name, port), name=name, port=port)


def _looks_like_network(text: str) -> bool:
    prefix = text.rsplit("/", 1)[1]
    return text.count("/") == 1 and prefix.isascii() and prefix.isdigit()


def _pattern_text(host: str, port: int | None) -> str:
    return host if port is None else f"{host}:{port}"


def parse_host_patterns(values: Any, *, label: str = "allowed_hosts") -> list[HostPattern]:
    """Validate a list of patterns (raises HostPatternError listing the first problem)."""
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise HostPatternError(f"{label} must be a list of host patterns")
    if len(values) > MAX_PATTERNS:
        raise HostPatternError(f"{label} may have at most {MAX_PATTERNS} entries")
    patterns: list[HostPattern] = []
    seen = set()
    for value in values:
        pattern = parse_host_pattern(value)
        if pattern.text not in seen:
            seen.add(pattern.text)
            patterns.append(pattern)
    return patterns


def host_allowed(patterns: Iterable[HostPattern], host: str, port: int) -> bool:
    host = normalize_host(host)
    return any(p.matches_name(host, port) for p in patterns)


def url_host_port(url: httpx.URL) -> tuple[str, int]:
    """(host as sent on the wire - IDNA-encoded, lower case - , port with scheme default)."""
    port = url.port or DEFAULT_PORTS.get(url.scheme, 0)
    return normalize_host(url.raw_host.decode("ascii")), port


# --- address classification ------------------------------------------------------------------


def blocked_reason(address: Address) -> str | None:
    """Why this address is not a public unicast target (None = allowed)."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            inner = blocked_reason(address.ipv4_mapped)
            return f"IPv4-mapped {inner}" if inner else None
        if address.is_unspecified:
            return "unspecified address"
        if address.is_loopback:
            return "loopback address"
        if address in _IPV4_COMPATIBLE:
            return "IPv4-compatible IPv6 address"
        if address.sixtofour is not None and (inner := blocked_reason(address.sixtofour)):
            return f"6to4 {inner}"
        if address in _NAT64_WELL_KNOWN:
            inner = blocked_reason(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
            return f"NAT64 {inner}" if inner else None
        if address.teredo is not None:
            return "Teredo address"
        if address.is_site_local:  # fec0::/10, deprecated but still routed in some networks
            return "site-local address"
    if address.is_unspecified:
        return "unspecified address"
    if address.is_loopback:
        return "loopback address"
    if address.is_link_local:
        return "link-local address"
    if address.is_multicast:
        return "multicast address"
    if isinstance(address, ipaddress.IPv4Address) and address in _SHARED_ADDRESS_SPACE:
        return "shared address space (100.64.0.0/10)"
    if address.is_private:
        return "private network address"
    if address.is_reserved:
        return "reserved address"
    if not address.is_global:
        return "address that is not publicly routable"
    return None


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    seen: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        if sockaddr[0] not in seen:
            seen.append(sockaddr[0])
    return seen


# --- the guard -------------------------------------------------------------------------------


@dataclass
class HttpGuard:
    """The policy of outbound requests: every target must be public unless an admin allowed it.
    One per run; cheap to build."""

    allowed_hosts: list[HostPattern] = field(default_factory=list)
    resolver: Resolver = system_resolver

    @classmethod
    def from_hosts(cls, lines: list[str], resolver: Resolver | None = None) -> HttpGuard:
        """From the stored allow-list; an entry that is no pattern is left out (never fail open)."""
        patterns = []
        for line in lines:
            try:
                patterns.append(parse_host_pattern(line))
            except HostPatternError:
                continue
        return cls(allowed_hosts=patterns, resolver=resolver or system_resolver)

    def scope(self) -> GuardScope:
        return GuardScope(self)


class GuardScope:
    """Resolves and checks each (host, port) once and pins the approved address."""

    def __init__(self, guard: HttpGuard) -> None:
        self.guard = guard
        self._pins: dict[tuple[str, int], str] = {}
        self._lock = threading.Lock()

    def check_url(self, url: httpx.URL) -> str:
        """Raise BlockedTarget or return the address the request will connect to."""
        host, port = url_host_port(url)
        return self.pin(host, port)

    def pin(self, host: str, port: int) -> str:
        host = normalize_host(host)
        with self._lock:
            pinned = self._pins.get((host, port))
        if pinned is not None:
            return pinned
        address = self._approve(host, port)
        with self._lock:
            return self._pins.setdefault((host, port), address)

    def _approve(self, host: str, port: int) -> str:
        literal = _ip_or_none(host)
        if literal is not None:
            addresses = [literal]
        else:
            try:
                answers = self.guard.resolver(host, port)
            except (OSError, UnicodeError) as exc:
                raise BlockedTarget(f"Cannot resolve host {host!r}: {exc}") from None
            addresses = []
            for answer in answers:
                parsed = _ip_or_none(str(answer).split("%", 1)[0])
                if parsed is None:
                    raise BlockedTarget(f"Host {host!r} resolved to an invalid address")
                addresses.append(parsed)
            if not addresses:
                raise BlockedTarget(f"Cannot resolve host {host!r}")
        name_allowed = host_allowed(self.guard.allowed_hosts, host, port)
        for address in addresses:
            reason = blocked_reason(address)
            if reason is None or name_allowed:
                continue
            if any(p.matches_address(address, port) for p in self.guard.allowed_hosts):
                continue
            shown = host if literal is not None else f"{host} ({address})"
            raise BlockedTarget(
                f"Blocked by the SSRF guard: {shown} is a {reason}. An instance admin can "
                f"add '{_pattern_text(host if literal is None else _bracket(literal), port)}' "
                "to the hosts HTTP Request may call.")
        return str(addresses[0])


def _bracket(address: Address) -> str:
    return f"[{address}]" if address.version == 6 else str(address)


# --- pinned transport (real network) -------------------------------------------------------


class _PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, scope: GuardScope, inner: httpcore.NetworkBackend | None = None) -> None:
        self._scope = scope
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                    local_address: str | None = None, socket_options=None) -> httpcore.NetworkStream:
        try:
            address = self._scope.pin(host, port)
        except BlockedTarget as exc:
            raise httpcore.ConnectError(str(exc)) from None
        return self._inner.connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                       socket_options=socket_options)

    def connect_unix_socket(self, path: str, timeout: float | None = None,
                            socket_options=None) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("Unix sockets are not allowed")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


_ssl_context = None
_ssl_lock = threading.Lock()
_unverified_context = None


def _shared_ssl_context(verify: bool = True):
    """One verified client SSL context for all node runs (building one costs ~5 ms); `verify` False: one that checks
    no certificate, for an HTTP Request told so (plan 80: a server of one's own with a self-signed certificate)."""
    global _ssl_context, _unverified_context
    with _ssl_lock:
        if verify:
            if _ssl_context is None:
                _ssl_context = httpx.create_ssl_context()
            return _ssl_context
        if _unverified_context is None:
            _unverified_context = httpx.create_ssl_context(verify=False)
        return _unverified_context


class PinnedTransport(httpx.HTTPTransport):
    """httpx transport whose connections go to the address the GuardScope approved.

    No proxies from the environment (a proxy would resolve the host itself)."""

    def __init__(self, scope: GuardScope, inner_backend: httpcore.NetworkBackend | None = None, *,
                 verify: bool = True) -> None:
        context = _shared_ssl_context(verify)
        super().__init__(verify=context)
        self._pool.close()
        # httpx 0.28 has no public hook for the network backend; replace the pool it built
        # (same defaults). tests/test_ssrf.py checks this against a real local server.
        self._pool = httpcore.ConnectionPool(ssl_context=context,
                                             network_backend=_PinnedBackend(scope, inner_backend))
