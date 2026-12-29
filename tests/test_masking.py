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
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus
from xml.sax.saxutils import escape, quoteattr

import pytest
from markupsafe import escape as jinja_escape
from sqlalchemy import select

from flowyard import i18n, masking, nodes
from flowyard.credentials import runtime
from flowyard.credentials import service as credentials
from flowyard.models import Execution, ExecutionStep
from flowyard.nodes.base import NodeType
from tests._engine import definition, edge, fields, node
from tests._world import build
from tests.test_run_to_a_step import run_now, start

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


# --- a value in what an expression says of it (security review before 1.3.2) ---------------------------------------------

TOKEN = "nobody-ever-gave-out-this-one-as-it-is-made-of-plain-words-and-long-enough-that-its-end-is-cut-off-in-a-sentence"


class _Echo(NodeType):
    type, label, description, group = "testEcho", "Echo", "Answers with what it was given.", "action"
    params: ClassVar[list[dict[str, Any]]] = []
    credential_slots: ClassVar[list[dict[str, Any]]] = [{"name": "auth", "label": "Auth", "types": ["bearer"]}]

    @staticmethod
    def run_item(ctx, index, item):
        token = ctx.credential("auth")["token"]
        return [{"json": {"body": f"Invalid token {token} given", "token": token, "long": "x " * 30 + token, "url": f"https://api.example.com/a?token={token}&b=1"}}]


@pytest.mark.parametrize("asked", ["{{ json.body | fromjson }}", "{{ json.token | amount }}", "{{ json.token | plus(1) }}", "{{ json.token | rounded }}", "{{ json.token | date('YYYY') }}", "{{ json.token | number }}",
                                   "{{ json.long | number }}", "{{ [1].index(json.long ~ json.long) }}", "{{ json.url | amount }}", "{{ '2026-01-01' | date('YYYY', json.token) }}", "{{ regex_test('a', json.token ~ '(') }}",
                                   "{{ regex_test('a', '(' ~ json.long) }}", "{{ json[json.token].x() }}", "{{ json[json.long].x() }}", "{{ json.token | date }}", "{{ [json.token] | sum }}", "{{ steps[json.token][0].a.b() }}",
                                   "{{ origin[json.long].a }}"])
def test_no_part_of_a_secret_stands_in_what_is_said_of_a_value(client, monkeypatch, asked):
    """A service told the token back, and an expression that could not read it said the first letters: they were cut before the token was
    looked for, and a part of it nobody finds. The run kept 66 letters of 82, and what tells of its failure too."""
    monkeypatch.setitem(nodes.REGISTRY, "testEcho", _Echo)
    people, ids = build(client.app.state.database)
    database = client.app.state.database
    with database.session() as db:
        key = credentials.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Key", type="bearer", production={"token": TOKEN}, production_hosts="api.example.com",
                                 uat_uses_production=True).id
    both = [node(name, "set", name, fields(("x", asked)), 400, settings=settings) for name, settings in (("g", {"on_error": "error_output"}), ("f", {}))]
    flow = definition([node("m", "manualTrigger", "Start"), {**node("u", "testEcho", "Service", None, 200), "credentials": {"auth": key}}, *both], [edge("m", "u"), edge("u", "g"), edge("g", "f", "error")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    assert run_now(client, run_id)[0] == "error"
    with database.session() as db:
        run = db.get(Execution, run_id)
        said = [i18n.translate_with(run.error_message, language, **run.error_values) for language in ("en", "cs")]
        said += [json.dumps([step.error, step.outputs, step.input], ensure_ascii=False) for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id))]
    assert not [one for one in said if any(TOKEN[at:at + 9] in one for at in range(len(TOKEN) - 9))], said[0]


def test_the_beginning_of_a_value_ends_where_a_word_does():
    from flowyard.engine.explained import begun

    assert begun("12 500 Kč", 50) == "12 500 Kč" and begun(12.5, 50) == "12.5" and begun("a" * 50, 50) == "a" * 50
    assert begun("one two three", 9) == "one two…" and begun("one two three", 7) == "one two…" and begun("one two\nthree", 8) == "one two…"
    assert begun("a" * 51, 50) == "…" and begun(" " + "a" * 60, 50) == "…"
