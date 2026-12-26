# SPDX-License-Identifier: AGPL-3.0-or-later
"""Failed-login limits (from Flowyard's prototype)."""
import threading
import time

import pytest

from flowyard.login_throttle import LoginThrottle, RateLimiter


def allowed(throttle: LoginThrottle, ip: str, email: str) -> bool:
    """Whether a try would get through now (it counts nothing)."""
    return throttle._allows(ip, email, True)


def failed(throttle: LoginThrottle, ip: str, email: str) -> None:
    """One more failure, whatever the limits say."""
    throttle._count(ip, email, True)


def test_window_per_ip_and_account():
    now = [0.0]
    throttle = LoginThrottle(clock=lambda: now[0])
    for _ in range(5):
        failed(throttle, "1.2.3.4", "a@b.c")
    assert not allowed(throttle, "1.2.3.4", "a@b.c")
    assert allowed(throttle, "1.2.3.4", "other@b.c")
    now[0] = 15 * 60 + 1
    assert allowed(throttle, "1.2.3.4", "a@b.c")


def test_twenty_failures_block_the_address():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(20):
        failed(throttle, "9.9.9.9", f"user{i}@x")
    assert not allowed(throttle, "9.9.9.9", "fresh@x")
    assert allowed(throttle, "8.8.8.8", "fresh@x")


def test_other_addresses_not_locked_out():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for _ in range(5):
        failed(throttle, "1.1.1.1", "victim@x")
    assert not allowed(throttle, "1.1.1.1", "victim@x")
    assert allowed(throttle, "2.2.2.2", "victim@x")
    for i in range(10):
        failed(throttle, f"3.3.3.{i}", "victim@x")  # distributed guessing: account limit reached
    assert allowed(throttle, "2.2.2.2", "victim@x")  # a clean address still gets its try
    failed(throttle, "2.2.2.2", "victim@x")
    assert not allowed(throttle, "2.2.2.2", "victim@x")  # one failure is all it gets now
    throttle.succeeded("1.1.1.1", "victim@x")
    assert allowed(throttle, "1.1.1.1", "victim@x")


def test_rate_limiter_memory_is_bounded():
    now = [0.0]
    limiter = RateLimiter(limit=3, window_seconds=60, clock=lambda: now[0], max_keys=100)
    for i in range(50):
        assert not limiter.blocked(f"probe-{i}@x")
    assert len(limiter._hits) == 0  # blocked() never creates entries
    for i in range(1000):
        limiter.hit(f"user-{i}@x")
    assert len(limiter._hits) <= 100
    for _ in range(3):
        limiter.hit("victim@x")
    assert limiter.blocked("victim@x")  # the newest keys survive a sweep
    now[0] = 61
    limiter.hit("later@x")
    assert not limiter.blocked("victim@x")


def test_default_cap_is_ten_thousand_keys():
    assert LoginThrottle().by_ip.max_keys == 10_000


def test_ipv6_failures_count_for_the_whole_64():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(20):
        failed(throttle, f"2001:db8:1:2::{i + 1:x}", f"user{i}@x")  # a new address for every guess
    assert not allowed(throttle, "2001:db8:1:2:ffff:ffff:ffff:ffff", "fresh@x")
    assert allowed(throttle, "2001:db8:1:3::1", "fresh@x")  # the neighbouring /64 is somebody else


def test_ipv6_account_and_address_limit_is_per_64():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(5):
        failed(throttle, f"2001:db8:1:2::{i + 1}", "a@b.c")
    assert not allowed(throttle, "2001:db8:1:2::99", "a@b.c")
    assert allowed(throttle, "2001:db8:1:3::1", "a@b.c")


def test_ipv6_fresh_address_rule_is_per_64():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(10):
        failed(throttle, f"2001:db8:{i}::1", "victim@x")  # distributed guessing: account limit reached
    assert allowed(throttle, "2001:db8:ffff::1", "victim@x")  # a clean /64 still gets its try
    failed(throttle, "2001:db8:ffff::1", "victim@x")
    assert not allowed(throttle, "2001:db8:ffff::2", "victim@x")  # another address of it is not clean
    assert not allowed(throttle, "2001:db8::5", "victim@x")  # nor one of a /64 that guessed before


def test_ipv4_addresses_are_counted_one_by_one():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(20):
        failed(throttle, "10.1.2.3", f"user{i}@x")
    assert not allowed(throttle, "10.1.2.3", "fresh@x")
    assert allowed(throttle, "10.1.2.4", "fresh@x")


def test_ipv4_mapped_ipv6_counts_as_the_ipv4_address():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(10):
        failed(throttle, "::ffff:10.1.2.3", f"user{i}@x")
    for i in range(10, 20):
        failed(throttle, "10.1.2.3", f"user{i}@x")
    assert not allowed(throttle, "10.1.2.3", "fresh@x")
    assert not allowed(throttle, "::ffff:10.1.2.3", "fresh@x")
    assert allowed(throttle, "::ffff:10.1.2.4", "fresh@x")  # not lumped into one IPv6 /64


def test_success_from_another_address_of_the_64_clears_its_failures():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for _ in range(5):
        failed(throttle, "2001:db8:1:2::1", "a@b.c")
    throttle.succeeded("2001:db8:1:2::2", "a@b.c")
    assert allowed(throttle, "2001:db8:1:2::1", "a@b.c")


def test_a_value_that_is_not_an_address_is_used_as_it_is():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(20):
        failed(throttle, "testclient", f"user{i}@x")
    assert not allowed(throttle, "testclient", "fresh@x")
    assert allowed(throttle, "", "fresh@x")


def test_ipv6_48_is_limited_as_a_whole():
    """A /48 (a tunnel broker gives one away) holds 65,536 /64s: per /64 alone it would be
    65,536 fresh clients."""
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(199):
        failed(throttle, f"2001:db8:1:{i:x}::1", f"user{i}@x")  # a new /64 for every guess
    assert allowed(throttle, "2001:db8:1:ffff::1", "fresh@x")
    failed(throttle, "2001:db8:1:ffff::1", "user199@x")
    assert not allowed(throttle, "2001:db8:1:fffe::1", "fresh@x")  # 200 failures: the whole /48 waits
    assert allowed(throttle, "2001:db8:2::1", "fresh@x")  # the neighbouring /48 is somebody else


def test_ipv6_fresh_client_rule_is_per_56():
    """A home network usually gets a /56: 256 /64s, but one household, so one try."""
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(10):
        failed(throttle, f"2001:db8:{i}::1", "victim@x")  # distributed guessing: account limit reached
    failed(throttle, "2001:db8:ff:1::1", "victim@x")
    assert not allowed(throttle, "2001:db8:ff:2::1", "victim@x")  # another /64 of the same /56
    assert allowed(throttle, "2001:db8:ff:100::1", "victim@x")  # the next /56 of the same /48 is fresh


def test_one_48_gets_at_most_200_guesses_at_an_account():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(10):
        failed(throttle, f"198.51.100.{i}", "victim@x")  # the account is under attack already
    guesses = 0
    for i in range(0, 65536, 64):  # 1,024 /64s of one /48, four in each of its 256 /56s
        address = f"2001:db8:1:{i:x}::1"
        if allowed(throttle, address, "victim@x"):
            failed(throttle, address, "victim@x")
            guesses += 1
    assert guesses == 200


def test_success_clears_the_56_for_the_fresh_client_rule():
    """As for an IPv4 address: the real user's typos stop counting against their network
    once they sign in, also from another /64 of it."""
    throttle = LoginThrottle(clock=lambda: 0.0)
    failed(throttle, "2001:db8:ff:1::1", "victim@x")  # a typo
    throttle.succeeded("2001:db8:ff:2::1", "victim@x")  # then signed in, from another device at home
    for i in range(10):
        failed(throttle, f"2001:db8:{i}::1", "victim@x")  # later: distributed guessing
    assert allowed(throttle, "2001:db8:ff:3::1", "victim@x")


def test_a_flood_of_new_keys_keeps_failures_inside_the_window():
    """The cap on keys must not let an attacker wipe recent failures by making up new keys."""
    limiter = RateLimiter(limit=3, window_seconds=60, clock=lambda: 0.0, max_keys=100)
    for _ in range(3):
        limiter.hit("victim@x")
    for i in range(1000):
        limiter.hit(f"flood-{i}@x")
    assert len(limiter._hits) <= 100
    assert limiter.blocked("victim@x")


def test_flooding_the_throttle_does_not_make_a_client_fresh_again():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(10):
        failed(throttle, f"3.3.3.{i}", "victim@x")  # distributed guessing: account limit reached
    failed(throttle, "2.2.2.2", "victim@x")
    assert not allowed(throttle, "2.2.2.2", "victim@x")
    for i in range(1000):  # 20,000 failures from 1,000 other addresses, a new account each time
        for j in range(20):
            failed(throttle, f"10.0.{i // 256}.{i % 256}", f"flood-{i}-{j}@x")
    assert not allowed(throttle, "2.2.2.2", "victim@x")


def _yielding_clock() -> float:
    """A clock that lets the other threads run on every read: a check and a record that are
    not one step then let all of them pass the check (the GIL hides that with a plain clock)."""
    time.sleep(0.001)
    return time.monotonic()


@pytest.mark.parametrize("clock", [time.monotonic, _yielding_clock], ids=["plain-clock", "yielding-clock"])
def test_begin_lets_exactly_five_of_a_parallel_burst_through(clock):
    throttle, barrier, results = LoginThrottle(clock), threading.Barrier(40), []

    def attempt():
        barrier.wait()
        results.append(throttle.begin("203.0.113.9", "a@example.com"))

    threads = [threading.Thread(target=attempt) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(True) == 5


def test_success_takes_its_attempt_back():
    throttle = LoginThrottle()
    for n in range(25):  # one office IP, 25 people signing in correctly
        assert throttle.begin("198.51.100.7", f"user{n}@example.com")
        throttle.succeeded("198.51.100.7", f"user{n}@example.com")
    assert allowed(throttle, "198.51.100.7", "late@example.com")


def test_begin_counts_the_attempt_and_a_refusal_counts_nothing():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for _ in range(5):
        assert throttle.begin("1.2.3.4", "a@b.c")
    assert not allowed(throttle, "1.2.3.4", "a@b.c")  # five attempts
    assert not throttle.begin("1.2.3.4", "a@b.c")
    for i in range(14):  # the refused attempt was not counted: 5 + 14 = 19 for the client
        failed(throttle, "1.2.3.4", f"other{i}@b.c")
    assert allowed(throttle, "1.2.3.4", "fresh@b.c")


def test_success_takes_back_its_ipv6_allocation_attempt():
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(250):  # 250 people of one company's /48 sign in correctly
        assert throttle.begin(f"2001:db8:1:{i:x}::1", f"user{i}@x")
        throttle.succeeded(f"2001:db8:1:{i:x}::1", f"user{i}@x")
    assert allowed(throttle, "2001:db8:1:ffff::1", "late@x")


def test_success_takes_back_its_attempt_at_the_account():
    """A correct sign-in is not one of the account's failures: at 10 the account would refuse
    every network that has failed for it before."""
    throttle = LoginThrottle(clock=lambda: 0.0)
    for i in range(9):
        failed(throttle, f"3.3.3.{i}", "victim@x")  # nine typos from nine places
    assert throttle.begin("2.2.2.2", "victim@x")
    throttle.succeeded("2.2.2.2", "victim@x")
    assert allowed(throttle, "3.3.3.0", "victim@x")


def test_unhit_takes_back_the_newest_failure():
    now = [0.0]
    limiter = RateLimiter(limit=3, window_seconds=60, clock=lambda: now[0])
    limiter.hit("k")
    now[0] = 10
    limiter.hit("k")
    limiter.unhit("k")
    now[0] = 61  # the first failure has expired; the second would still count
    assert not limiter.has_hits("k")


def test_unhit_with_a_tag_takes_back_that_tag_only():
    limiter = RateLimiter(limit=2, window_seconds=60, clock=lambda: 0.0)
    limiter.hit("k", tag="a")
    limiter.hit("k", tag="b")
    limiter.unhit("k", tag="a")
    assert not limiter.has_hits("k", "a")
    assert limiter.has_hits("k", "b")
    assert not limiter.blocked("k")
    limiter.hit("k", tag="b")
    assert limiter.blocked("k")


def test_unhit_drops_an_emptied_key_and_ignores_an_unknown_one():
    limiter = RateLimiter(limit=3, window_seconds=60, clock=lambda: 0.0)
    limiter.unhit("unknown")
    limiter.hit("k", tag="a")
    limiter.unhit("k", tag="b")  # no failure with this tag: nothing to take back
    assert limiter.has_hits("k", "a")
    limiter.unhit("k")
    assert len(limiter._hits) == 0
