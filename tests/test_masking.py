# SPDX-License-Identifier: AGPL-3.0-or-later
"""A secret is hidden in whatever form it travels: whoever repeats a call writes it their own way (audit of 24. 12. 2026: a
password with & stood readable in a server's error page, one with / in a redirect's address)."""
import functools
import html
import json
import random
import re
import string
import time
from tests._speed import slower
from urllib.parse import quote, quote_plus
from xml.sax.saxutils import escape, quoteattr

import pytest
from markupsafe import escape as jinja_escape

from flowyard import masking
from flowyard.credentials import runtime

SECRETS = ["plain-Token_0.123", 'Zq7"/+=&%-s3cret', "it's <b> & more?", "žluťoučký kůň 100%", "back\\slash\\\\two", "tab\tand\nline", "emoji 🔑 key",
           "%41%2525", "&amp;", "a&b", "&&&", "~!@#$^*()[]{}|;:,", "  spaces  ", "\\\\\\", "🔑🔑🔑", "end\\",
           "pa\\éb", "a\\\x1b[0m", "x\\<y\\&z\\>", "a\\\nb\\\\\tc", "\\u0041\\x41\\n"]
AS_WRITTEN = {
    "as it is": str, "JSON": lambda one: json.dumps(one)[1:-1], "JSON with its letters": lambda one: json.dumps(one, ensure_ascii=False)[1:-1],
    "JSON in JSON": lambda one: json.dumps(json.dumps(one))[3:-3], "PHP's JSON": lambda one: json.dumps(one)[1:-1].replace("/", "\\/"),
    "Go's JSON": lambda one: json.dumps(one, ensure_ascii=False)[1:-1].replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"),
    "Python": lambda one: repr("'\"" + one)[4:-1], "Python's bytes": lambda one: repr(b"'\"" + one.encode())[5:-1],
    "an address": quote, "a parameter": lambda one: quote(one, safe=""), "JavaScript": lambda one: quote(one, safe="!~*'()"),
    "a form": quote_plus, "small letters": lambda one: re.sub("%[0-9A-F]{2}", lambda found: found[0].lower(), quote(one, safe="")),
    "an address in an address": lambda one: quote(quote(one), safe=""), "three times": lambda one: quote(quote(quote(one))),
    "a page": html.escape, "a page's text": lambda one: html.escape(one, quote=False), "Jinja": lambda one: str(jinja_escape(one)),
    "a page in a page": lambda one: html.escape(html.escape(one)), "XML": escape, "an attribute": lambda one: quoteattr(one)[1:-1],
    "a page in JSON": lambda one: json.dumps(html.escape(one))[1:-1], "numbers": lambda one: "".join(f"&#{ord(char)};" if not char.isalnum() or ord(char) > 127 else char for char in one)}


@pytest.mark.parametrize("form", AS_WRITTEN)
@pytest.mark.parametrize("secret", SECRETS)
def test_a_secret_is_hidden_however_it_is_written(secret, form):
    written = AS_WRITTEN[form](secret)
    said = masking.hide(f"key={written}; and again [{written}]", [secret])
    assert said == "key=••••; and again [••••]", written


def test_what_is_no_secret_stays():
    said = 'The value "a&c" of ab, a and b: 100% &amp; \\"more\\"'
    assert masking.hide(said, ["a&b", "Zq7/x"]) == said and masking.hide(said, []) == said
    assert masking.hide("abcdef", ["abc", "abcdef"]) == "••••"  # the longest first
    assert runtime.mask({"a&amp;b": ["a%26b", 5]}, ["a&b", "5"], numbers=True) == {"••••": ["••••", "••••"]}


@pytest.mark.parametrize(("secret", "text"), [
    ("\\" * 40 + "x", "\\" * 200_000), ("&" * 40 + "x", "&amp;" * 40_000 + "&" * 100_000), ("%" * 40 + "x", "%25" * 70_000),
    ('"' * 40 + "x", '\\"' * 100_000), ("a" + " " * 40 + "b", ("a" + "+ %20" * 20) * 4000), ("/" * 30, "\\/" * 100_000)])
def test_no_text_makes_the_search_slow(secret, text):
    began = time.thread_time()
    masking.hide(text + "x", [secret])
    assert time.thread_time() - began < 1.5 * slower()


@pytest.mark.parametrize("run", ["\\", "%5c", "%5C", "&#92;", "%25", "&amp;", "&#0", "\\u005c", "\\x5c", "\\U", "+", "%2", "&#x", "%E2%82", "&#0041;"])
def test_a_long_run_of_one_sign_is_read_once(run):
    """The search began anew at each of them: an answer of 200 KB from a service stopped the whole server for 8 s, one of
    10 MB for hours (last review of the audit)."""
    text = "Xk9mQ2 z9 " + run * (160_000 // len(run))
    began = time.thread_time()
    for secret in ("_Xk9mQ2", "\\Xk9mQ2", "\\\\\\z9", "%Xk9mQ2", "&z9;", "+z9+", '"z9"', "Xk9\\mQ2", "é_z9"):
        masking.hide(text, [secret])
    assert time.thread_time() - began < 5 * slower()


def test_a_thousand_secrets_are_looked_for_in_every_line_of_a_log():
    """Each was made a pattern of its own, and only five hundred were kept: every look at the log made them all again."""
    chosen = random.Random(1)
    secrets = ["".join(chosen.choice(string.printable[:94]) for _ in range(40)) for _ in range(1500)]
    line = "2026-12-26 03:00:00,000 INFO    flowyard.runs: run 123 of workflow 45 ended (100% of it) after 0.3 s"
    began = time.thread_time()
    assert [masking.hider(secrets)(line) for _ in range(20)] == [line] * 20
    assert masking.hide(f"key={json.dumps(secrets[7])}", secrets) == 'key="••••"'
    assert time.thread_time() - began < 3 * slower()


def test_any_secret_is_hidden_whoever_wrote_it_one_after_another():
    chosen, hands, left = random.Random(26), list(AS_WRITTEN), []
    letters = ["abcXYZ019!@#$^*()-_=+[]{};:,.?/|~`", "ab1\\\"'<>&", "ab1%25", "ab1&amp;lt#", "ab1\n\r\t\\", "ab1 +é", "ab1日本語😀\\", "ab1\x00\x1b\x7f\x85\\", "\\", "!@#"]
    for _ in range(6000):
        secret = "".join(chosen.choices(chosen.choice(letters), k=chosen.randint(6, 14)))
        by = chosen.choices(hands, k=chosen.choice((1, 1, 2, 2, 3)))
        written = functools.reduce(lambda text, hand: AS_WRITTEN[hand](text), by, secret)
        if masking.hide(f"<{written}>", [secret]) != "<••••>":
            left.append((secret, by, written))
    assert left == []


def test_what_is_made_of_the_secret_is_not_kept():
    assert masking.hide("a\\\"b " * 200_000, ['a"b']) == masking.MASK


def test_large_data_is_looked_through_quickly():
    rows = [{"id": number, "name": f"Žofie {number}", "note": 'He said "a & b" / 100%'} for number in range(20_000)]
    began = time.thread_time()
    assert runtime.mask(rows, ['Zq7"/+=&%-s3cret', "another-token-0123456789"]) == rows
    assert time.thread_time() - began < 1.5 * slower()
