# SPDX-License-Identifier: AGPL-3.0-or-later
"""Limits on sign-in attempts (in memory, per process; from Flowyard's prototype)."""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import deque
from collections.abc import Callable

WINDOW_SECONDS = 15 * 60
# IPv6 networks by prefix length: one client usually owns a /64, a home or small site gets a
# /56 (256 /64s), and a whole allocation - a company's, or one a tunnel broker gives away for
# free - is a /48 (65,536 /64s).
IPV6_CLIENT_PREFIX = 64
IPV6_SITE_PREFIX = 56
IPV6_ALLOCATION_PREFIX = 48


def _address(ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address, an IPv4-mapped IPv6 address as the IPv4 address; None if it is none."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _ipv6_network(address: ipaddress.IPv6Address, prefix: int) -> str:
    host_bits = 128 - prefix
    return str(ipaddress.IPv6Network((int(address) >> host_bits << host_bits, prefix)))


def _keys(ip: str) -> tuple[str, str, str | None]:
    """Who is counting, as (client, network, allocation) - see LoginThrottle. An IPv4 address is
    client and network on its own; an IPv6 address counts by its /64, /56 and /48 (a client
    picks a new address of its /64 for every guess at no cost); an IPv4-mapped IPv6 address
    counts as the IPv4 address; anything else (not an address) as it is."""
    address = _address(ip)
    if address is None:
        return ip, ip, None
    if address.version == 4:
        return str(address), str(address), None
    return (_ipv6_network(address, IPV6_CLIENT_PREFIX), _ipv6_network(address, IPV6_SITE_PREFIX),
            _ipv6_network(address, IPV6_ALLOCATION_PREFIX))


class _Failures:
    """One key's failures inside the window, oldest first, and how many of them carry each tag."""

    __slots__ = ("times", "tags")

    def __init__(self) -> None:
        self.times: deque[tuple[float, str | None]] = deque()
        self.tags: dict[str, int] = {}

    def add(self, now: float, tag: str | None) -> None:
        self.times.append((now, tag))
        if tag is not None:
            self.tags[tag] = self.tags.get(tag, 0) + 1

    def _forget_one(self, tag: str | None) -> None:
        if tag is not None:
            if self.tags[tag] == 1:
                del self.tags[tag]
            else:
                self.tags[tag] -= 1

    def expire(self, cutoff: float) -> int:
        """Drop the failures at or before the cutoff; returns how many are left."""
        times = self.times
        while times and times[0][0] <= cutoff:
            self._forget_one(times.popleft()[1])
        return len(times)

    def remove_newest(self, tag: str | None) -> None:
        """Drop the newest failure - the newest with this tag, if a tag is given."""
        for index in range(len(self.times) - 1, -1, -1):
            who = self.times[index][1]
            if tag is None or who == tag:
                del self.times[index]
                self._forget_one(who)
                return

    def untag(self, tag: str) -> None:
        """Keep the failures, forget that they were this one's."""
        if self.tags.pop(tag, None) is not None:
            self.times = deque((at, None if who == tag else who) for at, who in self.times)


class ClientLimit:
    """How often one client does something (opens a sign-in, asks for a door, types a wrong password of a form) in a
    window: an IPv4 address, or an IPv6 /64 `limit` times, its /56 twice and its /48 four times that (a client takes a
    new /64 of its network at no cost; review of the audit, 3). Each `what` is counted by itself."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self._levels = tuple(RateLimiter(limit=limit * times, window_seconds=window_seconds) for times in (1, 2, 4))
        self._lock = threading.Lock()  # so that allow() checks and counts at once

    def _counters(self, ip: str, what: str) -> list[tuple[RateLimiter, str]]:
        client, network, allocation = _keys(ip)
        found = [(self._levels[0], client), (self._levels[1], network if network != client else None),
                 (self._levels[2], allocation)]
        return [(level, f"{what}\n{key}") for level, key in found if key is not None]

    def blocked(self, ip: str, what: str = "") -> bool:
        """Whether the client or one of its networks is past its limit."""
        return any(level.blocked(key) for level, key in self._counters(ip, what))

    def count(self, ip: str, what: str = "") -> None:
        for level, key in self._counters(ip, what):
            level.hit(key)

    def allow(self, ip: str, what: str = "") -> bool:
        """Count one more of the client; False (not counted) when it is past its limit."""
        with self._lock:
            if self.blocked(ip, what):
                return False
            self.count(ip, what)
            return True

    def take_back(self, ip: str, what: str = "") -> None:
        """The one counted last was right: it counts no more."""
        for level, key in self._counters(ip, what):
            level.unhit(key)


class RateLimiter:
    """Counts failed attempts per key in a sliding window, with a bounded number of keys.

    A failure may carry a tag saying who failed, so one key's entry also answers "has this one
    failed here?" - and keeps that answer as long as the key's own count (see _sweep)."""

    def __init__(self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = 10_000) -> None:
        self.limit = limit
        self.window = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._hits: dict[str, _Failures] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str) -> int:
        """How many failures the key has inside the window (never creates an entry)."""
        failures = self._hits.get(key)
        return 0 if failures is None else failures.expire(self._clock() - self.window)

    def blocked(self, key: str) -> bool:
        with self._lock:
            return self._recent(key) >= self.limit

    def has_hits(self, key: str, tag: str | None = None) -> bool:
        """Any failure for this key inside the window - one with this tag, if a tag is given
        (never creates an entry)."""
        with self._lock:
            return self._recent(key) > 0 and (tag is None or tag in self._hits[key].tags)

    def hit(self, key: str, tag: str | None = None) -> None:
        with self._lock:
            now = self._clock()
            failures = self._hits.get(key)
            if failures is None:
                if len(self._hits) >= self.max_keys:
                    self._sweep(now)
                failures = self._hits[key] = _Failures()
            failures.expire(now - self.window)
            failures.add(now, tag)

    def _sweep(self, now: float) -> None:
        """Drop expired keys. If there are still too many, drop keys down to half the cap (so
        the O(n log n) sweep runs at most once per max_keys/2 new keys): those with the fewest
        failures inside the window first, among equals the least recently hit.

        Not simply the least recently hit: then anyone could wipe a count - a blocked account,
        a blocked network - early by failing with max_keys made-up keys (other e-mails, other
        addresses). Now wiping a count of n failures takes max_keys/2 other keys with more
        failures each (or as many, hit later), and the limits per client and per network count
        every one of those failures."""
        cutoff = now - self.window
        for key in list(self._hits):
            if not self._hits[key].expire(cutoff):
                del self._hits[key]
        if len(self._hits) >= self.max_keys:
            by_value = sorted(self._hits, key=lambda k: (len(self._hits[k].times), self._hits[k].times[-1][0]))
            for key in by_value[: len(self._hits) - self.max_keys // 2]:
                del self._hits[key]

    def unhit(self, key: str, tag: str | None = None) -> None:
        """Take back the key's newest failure (the newest with this tag, if a tag is given):
        an attempt counted before it was tried, that turned out right."""
        with self._lock:
            failures = self._hits.get(key)
            if failures is None:
                return
            failures.expire(self._clock() - self.window)
            failures.remove_newest(tag)
            if not failures.times:
                del self._hits[key]

    def untag(self, key: str, tag: str) -> None:
        """The key's failures still count, but no longer as this tag's."""
        with self._lock:
            failures = self._hits.get(key)
            if failures is not None:
                failures.untag(tag)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


class LoginThrottle:
    """Limits on failed sign-ins (15-minute windows).

    An attempt counts as failed from the moment it starts (begin); one that turns out right
    takes its count back (succeeded). Counting only after the password check would let a
    burst of parallel guesses all pass the check before the first of them is counted.

    - 20 failures per client (any account),
    - 5 failures per (client, account),
    - 10 failures per account from anywhere: from then on only networks that have not
      failed for this account yet get a try. Someone guessing from one machine cannot lock
      the real user out from another machine (a plain per-account block would), while
      guessing from many addresses still gets just one try per network,
    - IPv6 only: 200 failures per /48 (any account).

    A client is an IPv4 address, or an IPv6 /64. The network of the per-account rule is an
    IPv4 address, or an IPv6 /56 - a home's 256 /64s are one household, one try.
    Who owns a /48 owns 256 /56s and 65,536 /64s; the /48 limit keeps that to 200 guesses per
    window in all, against one account or many."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.by_ip = RateLimiter(limit=20, window_seconds=WINDOW_SECONDS, clock=clock)
        self.by_ip_email = RateLimiter(limit=5, window_seconds=WINDOW_SECONDS, clock=clock)
        # Every failure is tagged with its network, for the per-account rule.
        self.by_email = RateLimiter(limit=10, window_seconds=WINDOW_SECONDS, clock=clock)
        self.by_ipv6_allocation = RateLimiter(limit=200, window_seconds=WINDOW_SECONDS, clock=clock)
        # Around every check and record of several limiters, so begin() checks and counts in one
        # step. Separate from the limiters' own locks (taken inside it); nothing holding it may
        # call a method of this class that takes it again (threading.Lock is not reentrant).
        self._lock = threading.Lock()

    @staticmethod
    def _pair(client: str, email: str) -> str:
        return f"{client}\n{email}"

    def _counters(self, ip: str, email: str, client_too: bool) -> list[tuple[RateLimiter, str, str | None]]:
        """What an attempt counts for: each limiter with its key and the tag of the failure there."""
        client, network, allocation = _keys(ip)
        found = [(self.by_ip_email, self._pair(client, email), None), (self.by_email, email, network)]
        if client_too:
            found.append((self.by_ip, client, None))
            if allocation is not None:
                found.append((self.by_ipv6_allocation, allocation, None))
        return found

    def _allows(self, ip: str, email: str, client_too: bool) -> bool:
        return not any(limiter.blocked(key) and (tag is None or limiter.has_hits(key, tag))
                       for limiter, key, tag in self._counters(ip, email, client_too))

    def _count(self, ip: str, email: str, client_too: bool) -> None:
        for limiter, key, tag in self._counters(ip, email, client_too):
            limiter.hit(key, tag)

    def begin(self, ip: str, email: str, *, client_too: bool = True) -> bool:
        """Start a sign-in attempt: if the limits allow it, count it as failed right away and
        return True; otherwise count nothing and return False. Call succeeded() when it was right,
        take_back() when nobody could tell. Without `client_too` it is the same attempt under the
        account's other name (its entry in the directory): counted for that name, not once more for
        the client - twice as much told a stranger who is in the directory, and left an office ten
        tries, not twenty (audit of 24. 12. 2026)."""
        with self._lock:
            if not self._allows(ip, email, client_too):
                return False
            self._count(ip, email, client_too)
            return True

    def _take_back(self, ip: str, email: str, client_too: bool) -> None:
        for limiter, key, tag in self._counters(ip, email, client_too):
            limiter.unhit(key, tag)

    def take_back(self, ip: str, email: str, *, client_too: bool = True) -> None:
        """Nobody could check the attempt counted by begin() (the directory did not answer): as if it had not been. Ten
        people trying twice through an outage locked their office out, the local admin too (audit of 24. 12. 2026)."""
        with self._lock:
            self._take_back(ip, email, client_too)

    def succeeded(self, ip: str, email: str, *, client_too: bool = True) -> None:
        """The attempt counted by begin() was right: take it back. And it was the real user:
        their failures for this account stop counting against their client and their network
        (they still count for the account)."""
        client, network, _allocation = _keys(ip)
        with self._lock:
            self._take_back(ip, email, client_too)
            self.by_ip_email.reset(self._pair(client, email))
            self.by_email.untag(email, network)
