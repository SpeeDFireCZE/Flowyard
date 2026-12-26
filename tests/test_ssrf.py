# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SSRF guard of HTTP Request (design of runs, B6; design 0.1, 6.8). Taken from Flowyard's
prototype (same author); the guard is always on now, so the test of switching it off is gone, and the tests through HTTP Request are in test_http_step.py."""
from __future__ import annotations

import ipaddress

import httpcore
import httpx
import pytest

from flowyard.net.guard import (
    BlockedTarget,
    GuardScope,
    HostPatternError,
    PinnedTransport,
    blocked_reason,
    parse_host_pattern,
)
from flowyard.net.hosts import ascii_host, host_allowed

PUBLIC_TEST_ADDRESS = "93.184.216.34"


BLOCKED = [
    "127.0.0.1", "127.255.255.254", "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1",
    "169.254.169.254", "169.254.0.1", "100.64.0.1", "100.127.255.255", "0.0.0.0", "0.1.2.3",
    "224.0.0.1", "239.255.255.250", "255.255.255.255", "192.0.2.10", "198.51.100.1", "203.0.113.5",
    "198.18.0.1", "240.0.0.1",
    "::1", "::", "fc00::1", "fd12:3456::1", "fe80::1", "ff02::1", "ff0e::1",
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "::ffff:192.168.0.1",
    "::127.0.0.1", "::10.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::1", "2002:a00:1::",
    "2001::1", "2001:db8::1", "fec0::1", "2002:808:808::1",  # 6to4 is not publicly routable either
    "168.63.129.16", "::ffff:168.63.129.16",  # Azure's own server inside each of its machines
]
PUBLIC = ["93.184.216.34", "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8",
          "64:ff9b::808:808"]


@pytest.mark.parametrize("address", BLOCKED)
def test_blocked_address_ranges(address):
    assert blocked_reason(ipaddress.ip_address(address)) is not None, address


@pytest.mark.parametrize("address", PUBLIC)
def test_public_addresses_pass(address):
    assert blocked_reason(ipaddress.ip_address(address)) is None, address


def guard(records=None, allowed=()):
    records = records or {}

    def resolver(host, port):
        return records.get(host, [PUBLIC_TEST_ADDRESS])

    return GuardScope(allowed, resolver)


def check(g, url):
    return g.check_url(httpx.URL(url))


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://[::1]:8080/", "http://[::ffff:127.0.0.1]/", "http://[::ffff:7f00:1]/",
    "http://169.254.169.254/latest/meta-data/", "http://[fe80::1%25eth0]/", "http://0.0.0.0:3006/",
    "http://[64:ff9b::7f00:1]/",
])
def test_literal_private_targets_are_refused(url):
    with pytest.raises(BlockedTarget, match="SSRF guard"):
        check(guard(), url)


@pytest.mark.parametrize("host", ["0x7f.1", "2130706433", "127.1", "localhost", "LOCALHOST."])
def test_numeric_and_local_names_through_the_system_resolver(host):
    with pytest.raises(BlockedTarget):  # blocked as loopback (or refused as unresolvable)
        GuardScope().check_url(httpx.URL(f"http://{host}/"))


def test_names_resolving_to_private_addresses_are_refused():
    g = guard({"intranet.test": ["10.1.2.3"], "mixed.test": [PUBLIC_TEST_ADDRESS, "192.168.0.10"],
               "v6.test": ["fd00::5"]})
    for url in ("http://intranet.test/", "http://mixed.test/", "https://v6.test/"):
        with pytest.raises(BlockedTarget, match="SSRF guard"):
            check(g, url)
    assert check(g, "https://public.test/") == (PUBLIC_TEST_ADDRESS,)


def test_unresolvable_host_is_refused():
    def resolver(host, port):
        raise OSError("Name or service not known")

    with pytest.raises(BlockedTarget, match="was not found"):
        GuardScope(resolver=resolver).check_url(httpx.URL("http://nowhere.test/"))


def test_allow_list_entries():
    g = guard({"svc.internal": ["10.1.2.3"], "a.corp.test": ["10.9.9.9"], "named.test": ["10.20.1.1"]},
              allowed=["10.0.0.5:8080", "svc.internal", "*.corp.test:443", "10.20.0.0/16", "[fd00::7]"])
    assert check(g, "http://10.0.0.5:8080/") == ("10.0.0.5",)
    assert check(g, "http://svc.internal:9999/") == ("10.1.2.3",)  # name without port = any port
    assert check(g, "https://a.corp.test/") == ("10.9.9.9",)
    assert check(g, "http://named.test/") == ("10.20.1.1",)  # resolved address inside an allowed network
    assert check(g, "http://[fd00::7]:81/") == ("fd00::7",)
    assert check(g, "http://[::ffff:10.0.0.5]:8080/") == ("::ffff:10.0.0.5",)  # same address, mapped form
    for url in ("http://10.0.0.5:8081/", "http://a.corp.test/", "http://10.0.0.6:8080/", "http://[fd00::8]/"):
        with pytest.raises(BlockedTarget):
            check(g, url)


@pytest.mark.parametrize("bad", ["http://x", "x/y", "*", "a*.b", "[::1", "host:0", "host:70000", "10.0.0.0/40",
                                 "-bad.test", "a..b", "1.2.3.4/8/9", 5])
def test_invalid_patterns(bad):
    with pytest.raises(HostPatternError):
        parse_host_pattern(bad)


def _said(pattern):
    return str(pattern.name or pattern.suffix or pattern.address or pattern.network), pattern.port


def test_pattern_normalization():
    assert [_said(parse_host_pattern(p)) for p in ("Example.COM.", "*.Example.com:443", "fd00::1", "[FD00::1]:80",
                                                   "10.1.2.3/8", "bücher.test", "faß.test", "my_service:8080")] == [
        ("example.com", None), (".example.com", 443), ("fd00::1", None), ("fd00::1", 80), ("10.0.0.0/8", None),
        ("xn--bcher-kva.test", None), ("xn--fa-hia.test", None), ("my_service", 8080)]  # never fass.test, another host


# --- the audit of 24. 12. 2026 (area A6) ------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://10.0.0.5%.corp.test/", "http://127.0.0.1%.corp.test:8080/", "http://169.254.169.254%25.corp.test/latest/",
    "http://[::1%25.corp.test]/", "http://203.0.113.9<.corp.test/", "http://10.0.0.5%00.corp.test/"])
def test_an_address_written_as_a_name_is_no_name_of_the_list(url):
    """*.corp.test took it for a name, and the connection went to the address."""
    g = guard(allowed=["*.corp.test"])
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return
    with pytest.raises(BlockedTarget):
        g.check_url(parsed)


@pytest.mark.parametrize("host", ["203.0.113.9%.corp.test", "a.corp.test%", "a^b.corp.test", "a b.corp.test", "*.corp.test",
                                  "a..corp.test", "-a.corp.test", "x" * 64 + ".corp.test", ""])
def test_what_is_no_host_is_on_no_list(host):
    assert ascii_host(host) is None and not host_allowed(host, ["*.corp.test", host])


def test_a_refusal_says_no_address_of_the_inside_but_the_log_does(caplog):
    caplog.set_level("INFO", logger="flowyard.net")
    with pytest.raises(BlockedTarget) as refused:
        check(guard({"db.corp.test": ["10.1.2.3"]}), "http://db.corp.test:5432/")
    assert "db.corp.test:5432" in str(refused.value) and "10.1.2.3" not in str(refused.value.values)
    assert "10.1.2.3" in caplog.text


def test_the_next_address_is_tried_when_one_takes_no_connection():
    """localhost is ::1 first, and most of what runs there listens on 127.0.0.1 only."""
    from tests.fakes.http import Handler, serving

    class Hello(Handler):
        def do_GET(self):
            self.answer(200, {"ok": True})

    with serving(Hello) as host:
        port = int(host.rsplit(":", 1)[1])
        scope = guard({"both.test": ["::1", "127.0.0.1"]}, allowed=[f"both.test:{port}"])
        with httpx.Client(transport=PinnedTransport(scope, seconds=30)) as client:
            assert client.get(f"http://both.test:{port}/").json() == {"ok": True}


class _RecordingBackend(httpcore.NetworkBackend):
    def __init__(self):
        self.targets = []

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.targets.append((host, port))
        raise httpcore.ConnectError("recorded, not connecting")

    def connect_unix_socket(self, path, timeout=None, socket_options=None):  # pragma: no cover
        raise httpcore.ConnectError("no")

    def sleep(self, seconds):  # pragma: no cover
        pass


def test_dns_rebinding_cannot_swap_the_checked_address():
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])  # public at check time, loopback afterwards
    scope = GuardScope(resolver=lambda host, port: next(answers))
    backend = _RecordingBackend()
    with httpx.Client(transport=PinnedTransport(scope, inner_backend=backend, seconds=30)) as client:
        request = client.build_request("GET", "http://rebind.test/")
        scope.check_url(request.url)
        with pytest.raises(httpx.ConnectError):
            client.send(request)
    assert backend.targets == [("93.184.216.34", 80)]  # never the rebound loopback address


def test_pinned_transport_checks_hosts_that_were_not_pre_checked():
    backend = _RecordingBackend()
    scope = GuardScope(resolver=lambda host, port: ["10.0.0.1"])
    with httpx.Client(transport=PinnedTransport(scope, inner_backend=backend, seconds=30)) as client:
        with pytest.raises(httpx.ConnectError, match="SSRF guard"):
            client.get("http://sneaky.test/")
    assert backend.targets == []


def test_the_stored_allow_list_leaves_out_what_is_no_pattern():
    allowed = GuardScope(["10.0.0.5", "not a host", "", "*.corp.test:443"]).allowed
    assert [_said(pattern) for pattern in allowed] == [("10.0.0.5", None), (".corp.test", 443)]
