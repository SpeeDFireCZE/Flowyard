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
from types import SimpleNamespace
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus
from xml.sax.saxutils import escape, quoteattr

import pytest
from markupsafe import escape as jinja_escape
from sqlalchemy import select

from flowyard import i18n, masking, nodes
from flowyard.credentials import runtime
from flowyard.credentials import service as credentials
from flowyard.custom_steps import format as step_format
from flowyard.custom_steps import registry, trying
from flowyard.models import Execution, ExecutionStep
from flowyard.net import client as http
from flowyard.nodes.base import NodeType
from flowyard.nodes.services import notify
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
@pytest.mark.parametrize("token", [TOKEN, TOKEN.replace("-", " ")], ids=["one word", "words"])  # of a passphrase the first words stayed (review of 30. 12.)
def test_no_part_of_a_secret_stands_in_what_is_said_of_a_value(client, monkeypatch, asked, token):
    """A service told the token back, and an expression that could not read it said the first letters: they were cut before the token was
    looked for, and a part of it nobody finds. The run kept 66 letters of 82, and what tells of its failure too."""
    said = _said_by(client, monkeypatch, token, "set", fields(("x", asked)))
    assert not _left(token, said), said[0]


def _said_by(client, monkeypatch, token, kind, params):
    """What a run says and keeps whose step `kind` fails with data in which a service told a token back."""
    monkeypatch.setitem(nodes.REGISTRY, "testEcho", _Echo)
    people, ids = build(client.app.state.database)
    database = client.app.state.database
    with database.session() as db:
        key = credentials.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Key", type="bearer", production={"token": token}, production_hosts="api.example.com",
                                 uat_uses_production=True).id
    both = [{**node(name, kind, name, params, 400, settings=settings), "type_version": nodes.REGISTRY[kind].type_version} for name, settings in (("g", {"on_error": "error_output"}), ("f", {}))]
    flow = definition([node("m", "manualTrigger", "Start"), {**node("u", "testEcho", "Service", None, 200), "credentials": {"auth": key}}, *both], [edge("m", "u"), edge("u", "g"), edge("g", "f", "error")])
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    assert run_now(client, run_id)[0] == "error"
    with database.session() as db:
        run = db.get(Execution, run_id)
        said = [i18n.translate_with(run.error_message, language, **run.error_values) for language in ("en", "cs")]
        return said + [json.dumps([step.error, step.outputs, step.input, step.log], ensure_ascii=False) for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run_id))]


def _left(token, said):
    """The texts with nine letters of the token that stand together."""
    return [one for one in said if any(token[at:at + 9] in one for at in range(len(token) - 9))]


STARS = "z" * 120
CUSTOM = {"format": 1, "id": "test.cut", "version": "1.0.0", "name": "Cut", "icon": "httpRequest", "allowed": {"http": ["other.example.com"]}}
CALLS = {"HTTP": ("httpRequest", {"method": "POST", "url": "https://other.example.com/", "body": "{{ json }}"}), "GraphQL": ("graphql", {"url": "https://other.example.com/", "query": "{ a }", "variables": "{{ json }}"}),
         "custom": ("custom:test.cut", {"words": "{{ json.long }}"})}
ANSWERS = {"refused": lambda sent: http.Answer(400, {}, f"No such field here: {STARS} {sent}"), "no JSON": lambda sent: http.Answer(200, {}, f"{STARS * 4} {sent}"),
           "errors": lambda sent: http.Answer(200, {}, {"errors": [{"message": f"{STARS * 3}{STARS[60:]} {sent}"}]})}


@pytest.mark.parametrize(("call", "answer"), [("HTTP", "refused"), ("HTTP", "not reached"), ("GraphQL", "refused"), ("GraphQL", "no JSON"), ("GraphQL", "errors"), ("custom", "refused"), ("custom", "not reached")])
def test_no_part_of_another_step_s_secret_stands_where_an_answer_is_cut(client, monkeypatch, call, answer):
    """A token that one step got went on as data to another service, which told it back: what it said was cut after 200 letters, and the first half of the token stayed, for
    only the secrets of that call were looked for before (second look at the security fixes, 31. 12. 2026)."""
    step = registry.node_type(step_format.check({**CUSTOM, "fields": [{"name": "words", "label": "Words", "kind": "text"}], "operations": [{"name": "send", "label": "Send", "fields": ["words"], "blocks": [
        {"use": "http", "method": "POST", "url": "https://other.example.com/", "body": "{{ params.words }}"}]}]}))
    monkeypatch.setitem(nodes.REGISTRY, "custom:test.cut", step)

    def send(_method, _url, **more):
        sent = json.dumps(more.get("json_body"))
        sent = sent[sent.index(TOKEN):]  # so that the cut goes through it
        if answer == "not reached":
            raise http.RequestFailed("failed", detail="q" * 440 + " " + sent)
        return ANSWERS[answer](sent)

    monkeypatch.setattr("flowyard.nodes.base.http.send", send)
    kind, params = CALLS[call]
    said = _said_by(client, monkeypatch, TOKEN, kind, params)
    assert not _left(TOKEN, said), said[0]


@pytest.mark.parametrize("token", [TOKEN, TOKEN.replace("-", " ")], ids=["one word", "words"])
def test_no_part_of_a_secret_stands_in_what_code_throws(client, monkeypatch, token):
    said = _said_by(client, monkeypatch, token, "code", {"code": "throw new Error('The service said ' + 'x'.repeat(230) + ' ' + items[0].token)"})
    assert not _left(token, said), said[0]


@pytest.mark.parametrize("asked", ["{{ [1].index(params.words) }}", "{{ params.words | number }}"])
def test_no_part_of_a_secret_stands_in_what_a_block_of_a_custom_step_says(client, monkeypatch, asked):
    words = TOKEN.replace("-", " ")
    step = registry.node_type(step_format.check({**CUSTOM, "fields": [{"name": "words", "label": "Words", "kind": "text"}],
                                                 "operations": [{"name": "make", "label": "Make", "fields": ["words"], "blocks": [{"use": "items", "from": asked}]}]}))
    monkeypatch.setitem(nodes.REGISTRY, step.type, step)
    said = _said_by(client, monkeypatch, words, step.type, {"words": "{{ json.long ~ json.long }}"})
    assert not _left(words, said), said[0]


def test_no_part_of_a_secret_stands_in_what_a_try_of_a_custom_step_says(client):
    words = TOKEN.replace("-", " ")
    people, ids = build(client.app.state.database)
    database, box = client.app.state.database, client.app.state.secret_box
    blocks = [{"use": "items", "from": "{{ json.long | number }}"}, {"use": "http", "method": "GET", "url": "https://other.example.com/", "sign_in": True}]
    data = {**CUSTOM, "credential": {"kind": "bearer"}, "fields": [], "operations": [{"name": "make", "label": "Make", "fields": [], "blocks": blocks}]}
    with database.session() as db:
        key = credentials.create(db, people["mia"], box, project_id=ids["finance"], name="Key", type="bearer", production={"token": words}, production_hosts="other.example.com", uat_uses_production=True).id
    with database.session() as db:
        found = trying.try_operation(db, database, box, people["mia"], data, "make", {}, {"long": "it is " + words}, key)
    assert found["error"] and not _left(words, [json.dumps(found, ensure_ascii=False)]), found["error"]


def test_a_try_that_breaks_shows_no_part_of_a_secret_told_many_times_over(client, monkeypatch):
    people, ids = build(client.app.state.database)
    database, box = client.app.state.database, client.app.state.secret_box
    data = {**CUSTOM, "credential": {"kind": "bearer"}, "fields": [], "operations": [{"name": "make", "label": "Make", "fields": [], "blocks": [
        {"use": "http", "method": "GET", "url": "https://other.example.com/", "sign_in": True}]}]}
    with database.session() as db:
        key = credentials.create(db, people["mia"], box, project_id=ids["finance"], name="Key", type="bearer", production={"token": LONG_TOKEN}, production_hosts="other.example.com", uat_uses_production=True).id

    def broken(_step, _ctx, _index):
        raise RuntimeError(",".join([LONG_TOKEN] * 8))

    monkeypatch.setattr(trying.runtime, "run_item", broken)
    with database.session() as db:
        found = trying.try_operation(db, database, box, people["mia"], data, "make", {}, {}, key)
    assert "RuntimeError: ••••" in found["error"] and not _left(LONG_TOKEN, [found["error"]]), found["error"][-200:]


def test_no_part_of_another_step_s_secret_stands_in_what_notify_says_of_its_channels(monkeypatch):
    """The message goes out with a token of another step in it, and both channels tell it back."""
    from flowyard.engine import StepFailed
    from flowyard.masking import cut

    def refuse(_ctx, _title, text):
        raise StepFailed(notify.FAILED, detail=cut(f"no: {text}", 40))

    monkeypatch.setattr(notify, "SENDERS", {"discord": refuse, "ntfy": refuse})
    ctx = SimpleNamespace(kept={}, run=SimpleNamespace(hide=lambda value: runtime.mask(value, [TOKEN])))
    said, failed = notify.send(ctx, ["discord", "ntfy"], "", TOKEN)
    assert not _left(TOKEN, [*said.values(), notify.not_sent(failed).words()]) and "no: ••••" in said["discord"], said


LONG_TOKEN = "".join(random.Random(7).choices(string.ascii_letters + string.digits, k=803))  # as a JWT has


@pytest.mark.parametrize(("kind", "params"), [
    ("code", {"code": "throw new Error(Array(8).fill(items[0].token).join())"}),  # the child gives 5000 letters of it
    ("code", {"code": "console.log(Array(8).fill({name: 'x', token: items[0].token})); throw new Error('no')"}),
    ("testBroken", {}), ("httpRequest", {"url": "https://{{ json.token | lower }}/"})], ids=["thrown", "printed", "an error of the step's own", "a host"])
def test_a_secret_told_many_times_over_shows_no_part_of_itself(client, monkeypatch, kind, params):
    """The text is cut twice: far behind what is shown, through one of them, and once more. With those before it hidden, •••• for 803 letters, the part that was cut came
    near enough to be shown (31. 12. 2026)."""
    class Broken(_Echo):
        type, credential_slots = "testBroken", ()

        @staticmethod
        def run_item(ctx, index, item):
            raise RuntimeError(",".join([item["json"]["token"]] * 8))

    monkeypatch.setitem(nodes.REGISTRY, "testBroken", Broken)
    token = LONG_TOKEN.lower()
    said = _said_by(client, monkeypatch, token, kind, params)
    assert not _left(token, said), [one[-300:] for one in _left(token, said)][:1]


@pytest.mark.parametrize("seed", range(40))
def test_of_a_cut_text_no_part_of_a_secret_is_shown_wherever_the_cut_goes(seed):
    """Made up: secrets in all their forms between other words, and the cut anywhere."""
    made = random.Random(seed)
    secrets = ["".join(made.choices(string.ascii_letters + string.digits + "+/=&%\\\" <é", k=made.choice([12, 40, 300]))) for _ in range(3)]
    forms = list(AS_WRITTEN.values())
    pieces = [made.choice(forms)(one) for one in made.choices(secrets, k=12)]
    text = "".join(piece + made.choice([" ", ", ", " and then said ", "x", ""]) for piece in pieces)
    hide = masking.hider(secrets)
    whole = hide(text)
    for most in [made.randrange(len(text)) for _ in range(30)]:
        shown = hide(text, most)
        assert whole.startswith(shown.removesuffix(masking.MASK)) and len(shown) <= most + len(masking.MASK), (seed, most)
        assert not re.search("[A-Za-z0-9]{9}", re.sub("and then said", "", shown)), (seed, most, shown)
    assert hide(text, len(text)) == whole and hide("nothing to hide", 7) == "nothing"


def test_a_cut_text_knows_the_rest_of_it():
    from flowyard.masking import cut

    assert cut("abc", 3) == "abc" and type(cut("abc", 3)) is str and cut("abcd", 3) == "abc"
    assert runtime.mask(cut("say token-0123456789 to all", 12), ["token-0123456789"]) == "say ••••" and runtime.mask(cut("say token-0123456789 to all", 22), ["token-0123456789"]) == "say •••• t"
    assert runtime.mask({"a": [cut("abcdefgh", 3)]}, ["another"]) == {"a": ["abc"]} and cut(cut("say token-0123456789 to all", 12), 40) == "say token-01"


def test_the_beginning_of_a_value_ends_where_a_word_does():
    from flowyard.masking import begun

    assert begun("12 500 Kč", 50) == "12 500 Kč" and begun(12.5, 50) == "12.5" and begun("a" * 50, 50) == "a" * 50
    assert begun("one two three", 9) == "one two…" and begun("one two three", 7) == "one two…" and begun("one two\nthree", 8) == "one two…"
    assert begun("a" * 51, 50) == "…" and begun(" " + "a" * 60, 50) == "…"
