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
them. The `PinnedTransport` connects to one of exactly those (the URL, Host header, TLS SNI
and certificate check keep the host name), so a DNS answer that changes between check and
connect (DNS rebinding) cannot swap the target.
"""
# Taken from Flowyard's prototype (same author) with its tests; the guard cannot be switched off any more (B6) and its
# allow-list comes from Settings → Runs.


from __future__ import annotations

import contextlib
import functools
import ipaddress
import logging
import socket
import ssl
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import httpcore
import httpx
from httpcore._backends.sync import SyncStream  # there is no public one over a connection made before

from .. import i18n
from ..i18n_keys import N_
from ..masking import cut
from ..whole_numbers import whole
from .held import Held
from .hosts import HOST, ascii_host

log = logging.getLogger("flowyard.net")

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Resolver = Callable[[str, int], list[str]]

DEFAULT_PORTS = {"http": 80, "https": 443}

_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_AZURE = ipaddress.ip_address("168.63.129.16")  # public by its number, inside every machine of Azure

BLOCKED = N_("Blocked by the SSRF guard: {host} is {reason_label}. An admin can add {entry} to the hosts HTTP Request may "
             "call (Settings → Runs).")
NO_HOST = N_("{host} is no host.")
NOT_FOUND = N_("The host {host} was not found.")
LOOPBACK, PRIVATE = N_("a loopback address"), N_("an address of a private network")
LINK_LOCAL, MULTICAST = N_("a link-local address"), N_("a multicast address")
SHARED, UNSPECIFIED = N_("an address shared by a provider's customers"), N_("no address of a server")
PLATFORM, NOT_PUBLIC = N_("the platform's own address in Azure"), N_("an address the internet does not reach")


class HostPatternError(ValueError):
    pass


class BlockedTarget(Exception):
    """The request must not be sent (SSRF guard, unresolvable host): `message` a translation key, `values` fill it."""

    def __init__(self, message: str, **values: Any) -> None:
        self.message, self.values = message, values
        super().__init__(i18n.translate_with(message, i18n.SOURCE_LANGUAGE, **values))

    def said(self) -> dict[str, Any]:
        """As the values of a sentence with a place for {refused_said}."""
        return {"refused_said": self.message, **self.values}


# --- host patterns ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HostPattern:
    """An entry of the allowed hosts: a name, *.name, an address or a network, of one port or any."""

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
        return self.suffix is not None and host.endswith(self.suffix) and len(host) > len(self.suffix)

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
    """An IP literal (brackets and an IPv6 zone id like %eth0 or %25eth0 are ignored: only IPv6 has one)."""
    text = text.strip("[]")
    address, _, _zone = text.partition("%")
    try:
        return ipaddress.ip_address(address if ":" in address else text)
    except ValueError:
        return None


def _unmapped(address: Address) -> Address:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _parse_port(text: str, original: str) -> int:
    port = whole(text, 1, 65535)
    if port is None:
        raise HostPatternError(f"{original!r}: invalid port")
    return port


def _check_host_name(name: str, original: str) -> str:
    found = ascii_host(name)  # as the client sends it: bücher.de is xn--bcher-kva.de
    if found is None:
        raise HostPatternError(f"{original!r}: not a valid host name")
    return found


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
        return HostPattern(network=network)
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
        return HostPattern(address=address, port=port)
    if text.count(":") > 1:  # bare IPv6 address without brackets (no port possible)
        address = _ip_or_none(text)
        if address is None:
            raise HostPatternError(f"{original!r}: not a valid IPv6 address (use [addr]:port)")
        return HostPattern(address=address)
    if ":" in text:
        host, port_text = text.rsplit(":", 1)
        port = _parse_port(port_text, original)
    address = _ip_or_none(host)
    if address is not None:
        return HostPattern(address=address, port=port)
    if host.startswith("*."):
        return HostPattern(suffix=f".{_check_host_name(host[2:], original)}", port=port)
    if "*" in host:
        raise HostPatternError(f"{original!r}: '*' is only allowed as a leading '*.'")
    return HostPattern(name=_check_host_name(host, original), port=port)


def _looks_like_network(text: str) -> bool:
    prefix = text.rsplit("/", 1)[1]
    return text.count("/") == 1 and prefix.isascii() and prefix.isdigit()


def url_host_port(url: httpx.URL) -> tuple[str, int]:
    """(host as sent on the wire - IDNA-encoded, lower case - , port with scheme default)."""
    port = url.port or DEFAULT_PORTS.get(url.scheme, 0)
    return normalize_host(url.raw_host.decode("ascii")), port


# --- address classification ------------------------------------------------------------------


def blocked_reason(address: Address) -> str | None:
    """Why this address is not a public unicast target, a translation key (None = allowed)."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return blocked_reason(address.ipv4_mapped)
        if address.is_unspecified:
            return UNSPECIFIED
        if address.is_loopback:
            return LOOPBACK
        if address in _IPV4_COMPATIBLE or address.teredo is not None:
            return NOT_PUBLIC
        if address.sixtofour is not None and (inner := blocked_reason(address.sixtofour)):
            return inner
        if address in _NAT64_WELL_KNOWN:
            return blocked_reason(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
        if address.is_site_local:  # fec0::/10, deprecated but still routed in some networks
            return PRIVATE
    elif address == _AZURE:
        return PLATFORM
    elif address in _SHARED_ADDRESS_SPACE:
        return SHARED
    for wrong, reason in ((address.is_unspecified, UNSPECIFIED), (address.is_loopback, LOOPBACK),
                          (address.is_link_local, LINK_LOCAL), (address.is_multicast, MULTICAST),
                          (address.is_private, PRIVATE), (address.is_reserved or not address.is_global, NOT_PUBLIC)):
        if wrong:
            return reason
    return None


def system_resolver(host: str, port: int) -> list[str]:
    return list(dict.fromkeys(found[4][0] for found in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)))


# --- the guard -------------------------------------------------------------------------------


class GuardScope:
    """The guard of one call: every target must be public unless an admin allowed it (`allowed`: the stored list; an entry
    that is no pattern is left out, never open). It resolves and checks each (host, port) once and pins the approved
    addresses."""

    def __init__(self, allowed: Iterable[str] = (), resolver: Resolver | None = None) -> None:
        self.allowed: list[HostPattern] = []
        for line in allowed:
            with contextlib.suppress(HostPatternError):
                self.allowed.append(parse_host_pattern(line))
        self.resolver = resolver or system_resolver
        self._pins: dict[tuple[str, int], tuple[str, ...]] = {}

    def check_url(self, url: httpx.URL) -> tuple[str, ...]:
        """Raise BlockedTarget or return the addresses the request may connect to."""
        host, port = url_host_port(url)
        return self.pin(host, port)

    def pin(self, host: str, port: int) -> tuple[str, ...]:
        """The addresses of the host in the order the system gives them; every one is checked."""
        host = normalize_host(host)
        if (host, port) not in self._pins:
            self._pins[host, port] = self._approve(host, port)
        return self._pins[host, port]

    def _resolved(self, host: str, port: int) -> list[Address]:
        literal = _ip_or_none(host)
        if literal is not None:
            return [literal]
        if not HOST.fullmatch(host):
            raise BlockedTarget(NO_HOST, host=cut(host, 253))
        try:
            answers = self.resolver(host, port)
        except (OSError, UnicodeError):
            raise BlockedTarget(NOT_FOUND, host=host) from None
        found = [_ip_or_none(str(answer)) for answer in answers]
        if not found or None in found:
            raise BlockedTarget(NOT_FOUND, host=host)
        return found

    def _approve(self, host: str, port: int) -> tuple[str, ...]:
        """An address is let in by an entry that names it or its network; only a name by an entry of names, or
        "10.0.0.5" under a wildcard's end would open the inside. What a refusal says of a name leaves out the address
        it has: any account may ask for any name, and only the log tells an admin (audit of 24. 12. 2026)."""
        addresses = self._resolved(host, port)
        named = _ip_or_none(host) is None
        if not (named and any(entry.matches_name(host, port) for entry in self.allowed)):
            for address in addresses:
                reason = blocked_reason(address)
                if reason is not None and not any(entry.matches_address(address, port) for entry in self.allowed):
                    log.info("a call to %s was refused: %s is %s", host, address, reason)
                    entry = f"{host if named or address.version == 4 else f'[{address}]'}:{port}"
                    raise BlockedTarget(BLOCKED, host=host, reason_label=reason, entry=entry)
        return tuple(str(address) for address in addresses)


def checked_address(host: str, port: int, allowed: list[str], resolver: Resolver | None = None) -> str:
    """The address to connect to for `host`:`port`, for a library that takes one and tries no second: of several an IPv4
    one, which every server listens on. BlockedTarget when the guard refuses it. Never a second lookup between the check
    and the connection (DNS rebinding)."""
    return min(GuardScope(allowed, resolver).pin(host, port), key=lambda address: ":" in address)


# --- pinned transport (real network) -------------------------------------------------------


PIECE = 2**16  # what is sent at once


class _Clock:
    """How long a call may wait, `seconds` in all. The library gives its timeout to every piece of an answer anew, so a server
    that sent a byte at a time was waited for without end (audit of 24. 12. 2026). A large body has as long as its pieces go,
    each within `seconds`, and so has what comes after it: a file over a slow line takes longer than any answer."""

    def __init__(self, seconds: float) -> None:
        self.seconds, self.written = seconds, 0
        self.deadline = time.monotonic() + seconds

    def left(self, timeout: float | None) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ReadTimeout()
        return left if timeout is None else min(left, timeout)

    def went(self, size: int) -> None:
        self.written += size
        if self.written > PIECE:
            self.deadline = time.monotonic() + self.seconds


class _TimedStream(httpcore.NetworkStream):
    """A connection that ends with the call it serves."""

    def __init__(self, inner: httpcore.NetworkStream, clock: _Clock) -> None:
        self._inner, self._clock = inner, clock

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, self._clock.left(timeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        for start in range(0, len(buffer), PIECE):  # one large body is one buffer
            piece = buffer[start:start + PIECE]
            self._inner.write(piece, self._clock.left(timeout))
            self._clock.went(len(piece))

    def close(self) -> None:
        self._inner.close()

    def start_tls(self, ssl_context: Any, server_hostname: str | None = None,
                  timeout: float | None = None) -> httpcore.NetworkStream:
        return _TimedStream(self._inner.start_tls(ssl_context, server_hostname, self._clock.left(timeout)), self._clock)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _HeldBackend(httpcore.SyncBackend):
    """Connections that end with the run they work for, whatever they wait for (net/held.py)."""

    def __init__(self, held: Held) -> None:
        self._held = held

    def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                    socket_options=None) -> httpcore.NetworkStream:
        try:
            sock = self._held.connect(host, port, timeout, copied=True)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except TimeoutError:
            raise httpcore.ConnectTimeout() from None
        except OSError as error:
            raise httpcore.ConnectError(str(error)) from None
        return SyncStream(sock)


class _PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, scope: GuardScope, inner: httpcore.NetworkBackend, clock: _Clock) -> None:
        self._scope, self._inner, self._clock = scope, inner, clock

    def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                    local_address: str | None = None, socket_options=None) -> httpcore.NetworkStream:
        """To the first of the host's addresses that takes a connection: "localhost" is ::1 first, and most of what
        runs there listens on 127.0.0.1 only. One that does not answer leaves time for the others."""
        try:
            addresses = self._scope.pin(host, port)
        except BlockedTarget as exc:
            raise httpcore.ConnectError(str(exc)) from None
        for more, address in zip(range(len(addresses) - 1, -1, -1), addresses, strict=True):
            try:
                return _TimedStream(self._inner.connect_tcp(address, port, timeout=self._clock.left(timeout) / (more + 1),
                                                            local_address=local_address, socket_options=socket_options),
                                    self._clock)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as failed:
                problem = failed
        raise problem


@functools.cache
def _ssl_context(verify: bool) -> ssl.SSLContext:
    """One client SSL context for all calls (building one costs ~5 ms); `verify` False: one that checks no certificate,
    for an HTTP Request told so (plan 80: a server of one's own with a self-signed certificate)."""
    return httpx.create_ssl_context(verify=verify)


class PinnedTransport(httpx.HTTPTransport):
    """httpx transport whose connections go to the addresses the GuardScope approved, and end within `seconds` (_Clock) or
    with `held`.

    No proxies from the environment (a proxy would resolve the host itself)."""

    def __init__(self, scope: GuardScope, inner_backend: httpcore.NetworkBackend | None = None, *, seconds: float,
                 verify: bool = True, held: Held | None = None) -> None:
        context = _ssl_context(verify)
        super().__init__(verify=context)
        self._pool.close()
        # httpx 0.28 has no public hook for the network backend; replace the pool it built
        # (same defaults). tests/test_ssrf.py checks this against a real local server.
        self._pool = httpcore.ConnectionPool(
            ssl_context=context, network_backend=_PinnedBackend(
                scope, inner_backend or (_HeldBackend(held) if held else httpcore.SyncBackend()), _Clock(seconds)))
