# SPDX-License-Identifier: AGPL-3.0-or-later
"""What one expression may cost (audit of 24. 12. 2026). Everybody with an account has a personal project, so everybody
may work one out: 28 characters held the interpreter's lock for half an hour, in which nobody was served, and 31 filled
the server's memory. The sandbox is a list of what may be called, and what grows is counted before it is made."""
from __future__ import annotations

import functools
import json
import time
import tracemalloc
from datetime import UTC, datetime

import pytest
from jinja2.filters import FILTERS
from jinja2.tests import TESTS

from flowyard.engine import changes, expressions, filters, habits, limits, patterns, sandbox
from flowyard.engine.expressions import ExpressionError, default_engine
from tests._speed import slower

NOW = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)
OWN = {"one text", "a value", "a part", "a list or an object"}  # what the sandbox writes in place of ~, an attribute, a[1:] and [a, b]


def worked_out(source, **names):
    return default_engine.evaluate(source, {"json": {}, "items": [], "now": NOW, **names})


@pytest.mark.parametrize("source", [
    # by the square of a text's length, in one call that lets nobody else go on
    '{{ (":"*1000000).format() }}', '{{ ("%("*500000) % 1 }}', '{{ ("%"*1000000) % 1 }}', '{{ ("{a:"*300000).format(a=1) }}',
    '{{ ("a"*1000000).rfind("a"*250000+"b"+"a"*250000) }}', '{{ ("a"*1000000).rsplit("a"*250000+"b"+"a"*250000) }}',
    '{{ ("a"*1000000).rindex(sub="a"*5000) }}', '{{ ("a"*1000000).rpartition("a"*250000+"b"+"a"*250000) }}',
    '{{ ("a"*1000000)|trim("b"*900000+"a") }}', '{{ ("a"*1000000).strip("b"*900000+"a") }}',
    '{{ ("a"*1000000).lstrip("b"*900000+"a") }}', '{{ ("a"*1000000).rstrip("b"*900000+"a") }}',
    '{{ ([[1]]*900000)|sum(start=[])|length }}', '{{ 1|round(1000000000, "ceil") }}',
    '{{ ("f"*1000000)|int(0, 16) }}', '{{ (2**90000) * (2**90000) }}', '{{ ("a-"+"b"*300000).encode().decode("punycode") }}',
    '{{ ("ě"*300000).encode("punycode") }}', '{{ ("<!--"*250000)|striptags|length }}',
    '{{ now.strptime("1"*100000, "%d"*10) }}', '{{ now.strftime("%Y"*200000)|length }}',
    '{{ ("a"*400000)|wordwrap(1)|length }}', '{{ range(100000)|select("in", range(100000)|list)|list|length }}',
    '{{ (("ab,"*300000).split(",")|sort)|length }}',
    # a needle as long as is allowed, looked for from the right in the longest text there is; and brackets nobody closes
    '{{ (' + ' ~ '.join(['("a"*1000000)'] * 50) + ').rfind("a"*500 ~ "b" ~ "a"*499) }}', '{{ ("{"*1000000).format(1)|length }}',
    '{{ ("{"*1000000 ~ "}").format(1)|length }}',
    # as JavaScript calls them (engine/habits.py)
    '{{ (' + ' ~ '.join(['("a"*1000000)'] * 50) + ').lastIndexOf("a"*500 ~ "b" ~ "a"*499) }}', '{{ ("a"*1000000).includes("a"*500 ~ "b" ~ "a"*499) }}',
    '{{ range(1000000)|list|length }}{{ (range(300000)|list).indexOf(-1) }}', '{{ (("ab,"*300000).split(",")).sort().length }}',
    '{{ (("ab,"*300000).split(",")).join("-").length }}', '{{ ("ab,"*300000).split(",").reverse().includes("x") }}'])
def test_nothing_holds_the_server(source):
    began = time.thread_time()
    try:
        worked_out(source)
    except ExpressionError:
        pass
    assert time.thread_time() - began < (limits.EVALUATION_SECONDS + 1 if "select" in source else slower())


@pytest.mark.parametrize("source", [
    '{{ "a".encode() * 50000000 }}', '{{ "a".encode().center(50000000) }}', '{{ (1).to_bytes(50000000)|length }}',
    '{{ ("%999999999d".encode() % 1)|length }}',  # a gigabyte of 41 characters: a format of bytes was not looked at
    '{{ (1).from_bytes("a".encode()) }}', '{{ ("\t"*100000).expandtabs(10000)|length }}',
    '{{ ("a"*1000).translate({97: "b"*100000})|length }}', '{{ ("a"*1000).translate(["b"*100000]*98)|length }}',
    '{{ ("{0}"*1000).format("x"*1000000)|length }}', '{{ ("%(a)s"*1000) % {"a": "x"*1000000} }}',
    '{{ ("{0:9999}"*100000).format(1)|length }}', '{{ ("%9999d"*100000)|format(1)|length }}',
    '{{ ("a "*1000)|wordwrap(1, true, "b"*100000)|length }}', '{{ [1]|tojson(50000000)|length }}',
    '{{ ("http://a.bc "*1000)|urlize(none, false, "x"*90000)|length }}',
    '{{ ([10**4000]*200000)|string|length }}', '{{ ([10**4000]*200000)|join|length }}', '{{ "%s" % ([10**4000]*200000,) }}',
    # what is put together piece by piece: neither ~ nor + was counted
    '{{ ' + ' ~ '.join(['("a"*1000000)'] * 70) + ' }}', '{{ ' + ' + '.join(['("a"*1000000)'] * 20) + ' }}',
    '{{ ' + ' + '.join(['([1]*900000)'] * 20) + ' }}',
    '{{ [' + ', '.join(['range(100000)|map("center", 9000)'] * 3) + '] }}',
    '{{ [' + ', '.join(['("a,"*300000).split(",")'] * 40) + '] }}',
    # as JavaScript calls them (engine/habits.py)
    '{{ "a".padStart(50000000) }}', '{{ ("a"*100000).replaceAll("a", "b"*1000) }}', '{{ (1).toFixed(50000000) }}',
    '{{ ' + '("a"*1000000)' + '.concat("a"*1000000)' * 70 + ' }}', '{{ ' + '([1]*900000)' + '.concat([1]*900000)' * 20 + ' }}',
    '{{ ([10**4000]*200000).join() }}', '{{ (["a"*1000000]*1000).join("") }}', '{{ [' + ', '.join(['([1]*1000000).reverse()'] * 20) + '] }}'])
def test_nothing_fills_the_memory(source):
    began = time.thread_time()
    with pytest.raises(ExpressionError):
        worked_out(source)
    assert time.thread_time() - began < 3 * slower()


BIG = {"text": "a" * 250_000, "rows": [[1, 2]] * 25_000, "many": dict.fromkeys(map(str, range(12_500)), 1), "wide": "é" * 250_000,
       "quotes": "'" * 250_000, "odd": "\x01" * 250_000, "rockets": "🚀" * 100, "nan": [[float("nan")]] * 25_000, "words": "ab \n" * 100_000,
       "deep": functools.reduce(lambda inside, _level: [inside], range(90), list(range(25_000)))}


def _hundred(source):
    """A list of a hundred of it: what is made stays, all of it at once."""
    return "{{ [" + ", ".join([source] * 100) + "]|length }}"


@pytest.mark.parametrize("source", [
    # one after another they grew by a power (review of the audit's changes: 98 characters took gigabytes)
    '{{ json.text' + '.encode("utf-32").decode("latin-1")' * 8 + '|length }}', '{{ json.text' + '.encode().hex()' * 14 + '|length }}',
    '{{ json.wide' + '.encode().decode("latin-1")' * 12 + '|length }}', '{{ json.quotes' + '|shell_quote' * 8 + '|length }}',
    '{{ json.quotes' + '|e' * 100 + '|length }}', '{{ json.wide' + '|urlencode' * 60 + '|length }}',
    '{{ json.quotes' + '|tojson' * 14 + '|length }}', '{{ json.odd' + '|tojson' * 14 + '|length }}',
    # made anew each time, and all of it kept
    _hundred('json.text + "b"'), _hundred('json.text ~ "b"'), _hundred("json.text[1:]"), _hundred("json.rows[1:]"),
    _hundred("json.text|upper"), _hundred("json.text.lower()"), _hundred("json.text|reverse"), _hundred('json.text.strip("b")'),
    _hundred("json.rows.copy()"), _hundred("json.many.copy()"), _hundred("dict(json.many)"), _hundred("json.many|items|list"),
    _hundred("json.many.items()|list"), _hundred("json.many|dictsort"), _hundred("json.text|list"), _hundred("range(100000)|list"),
    _hundred("json.rows|reverse|list"), _hundred('json.text.split("a")'), _hundred("[1]*900000"),
    _hundred('range(100000)|map("string")|list'), _hundred("json.rows|sort"),
    _hundred('regex_replace(json.text, "a", "bc")'), _hundred('regex_split("a "*50000, " ")'), _hundred("json.rows|groupby(0)"),
    _hundred("json.rows|string"), _hundred('"%s" % json.text'), _hundred('"{}".format(json.text)'), _hundred("json.rows|tojson"),
    # what multiplies in one step
    "{{ json.deep|tojson(8)|length }}", "{{ [json.rows, json.rockets]|tojson|length }}", "{{ [json.nan]*10|tojson|length }}",
    "{{ ([json.text]*20 + [json.rockets])|tojson|length }}", "{{ [json.odd, json.odd]|tojson|length }}",
    "{{ json.nan|tojson(8)|length }}",
    "{{ " + "json.text.encode() + " * 20 + "json.text.encode() }}",
    # a list written in the expression holds one large text many times for nothing
    "{{ [" + "json.text, " * 100 + "]|string|length }}", '{{ ("%s" % [' + "json.text, " * 100 + "])|length }}",
    '{{ "{}".format([' + "json.text, " * 100 + "])|length }}", "{{ regex_test([" + "json.text, " * 100 + '], "x") }}',
    "{{ [" + "json.text, " * 100 + "]|tojson|length }}", "{{ [" + "json.text, " * 100 + "]|e|length }}",
    "{{ 'a'|replace([" + "json.text, " * 100 + "], 'b') }}", "{{ [1, 2]|join([" + "json.text, " * 100 + "]) }}",
    "{{ 'a b'|wordwrap(1, true, [" + "json.text, " * 100 + "]) }}",
    # a letter written as Python writes it is up to ten
    '{{ ("{0!r}"*20).format(json.odd)|length }}', '{{ (("%(a)r"*20) % {"a": json.odd})|length }}', '{{ ("%a"|format(json.odd))|length }}',
    "{{ (json.quotes ~ json.quotes)|tojson|length }}", _hundred("range(100000)|reverse|list"), "{{ [" + "range(100000), " * 100 + "] }}",
    # the pieces a text is taken into on the way
    _hundred('(json.text ~ "b").partition("b")'), "{{ json.words|title|length }}", "{{ json.words|wordcount }}",
    '{{ json.words.split(" ")|length }}', "{{ json.words.split()|length }}", "{{ json.words.splitlines()|length }}",
    "{{ [[[json.text]*1000]*1000]*1000 }}", "{{ [[json.text]*1000]|tojson|length }}",
    '{{ (json.text ~ json.text).encode("utf-32")|length }}',
    # the last review: many values of each element, a copy of each text in small letters, each & and < a text of its own
    '{{ range(20000)|sort(attribute="a," * 1000)|first }}', '{{ range(20000)|groupby("a." * 2000)|length }}',
    "{{ [" + "json.text, " * 100 + "]|sort|length }}", "{{ [" + "json.text, " * 100 + "]|unique|list|length }}",
    "{{ [" + "{'a': json.text}, " * 100 + "]|groupby('a')|length }}", "{{ [" + "{'a': json.text}, " * 100 + "]|sort(attribute='a')|length }}",
    "{{ {" + ", ".join(f"'{number}': json.text" for number in range(100)) + "}|dictsort(by='value')|length }}",
    "{{ ('&a' * 450000)|striptags|length }}", "{{ ('ab<>' * 240000)|striptags|length }}", "{{ ('ab ' * 320000)|striptags|length }}",
    "{{ (json.wide ~ json.wide)|upper|length }}", "{{ (json.wide ~ json.wide).title()|length }}",
    "{{ (json.text ~ json.text)|join('-')|length }}", "{{ '-'.join(json.text ~ json.text)|length }}",
    "{{ json.text|select|list|length }}", "{{ ('🚀' * 100000)|reject|list|length }}"])
def test_what_is_made_is_counted_in_bytes(source, monkeypatch):
    """The memory of one evaluation, with a budget of 2 MB: whatever is asked for, little more than that is taken."""
    monkeypatch.setattr(limits, "MAX_EVALUATION_SIZE", 2_000_000)
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 60)  # tracemalloc is slow
    tracemalloc.start()
    try:
        try:
            worked_out(source, json=BIG)
        except ExpressionError as refused:
            assert "too much data" in str(refused) or "too large" in str(refused) or "at most" in str(refused), refused
        assert tracemalloc.get_traced_memory()[1] < 7_000_000
    finally:
        tracemalloc.stop()


def test_what_a_list_written_in_an_expression_refers_to_is_counted(monkeypatch):
    """[json.a, json.a, …] == [json.b, json.b, …] of nine hundred lists as long as an answer held the server for six seconds."""
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 60)  # a busy machine
    names = {"json": {"a": [[number] for number in range(150_000)], "b": [[number] for number in range(150_000)]}}
    assert worked_out("{{ [json.a] == [json.b] }}", **names) is True
    assert worked_out("{{ {'all': json.a, 'n': 1}.n }}", **names) == 1
    for source in ("{{ [%s] == [%s] }}" % ("json.a, " * 100, "json.b, " * 100), "{{ json.b in (%s) }}" % ("json.a[1:], " * 100)):
        with pytest.raises(ExpressionError, match="too much data"):
            worked_out(source, **names)


def test_a_wrong_argument_is_said_without_writing_it():
    """str() of a list with a thousand references to a text took a gigabyte before the method said it takes no list."""
    refs = "[" + "json.text, " * 100 + "]"
    tracemalloc.start()
    try:
        for source in ("{{ 'a'.replace(%s, 'b') }}" % refs, "{{ 'a'.encode(%s) }}" % refs):
            with pytest.raises(ExpressionError, match="must be str, not list"):
                worked_out(source, json=BIG)
        assert tracemalloc.get_traced_memory()[1] < 2_000_000
    finally:
        tracemalloc.stop()
    assert worked_out("a: {{ json.name.encode() }}", json={"name": "Žofie"}) == "a: Žofie"


def test_what_no_encoding_has_is_written_in_a_few_ways():
    """ "namereplace" writes 87 letters for one: a text of 20 MB was two gigabytes."""
    assert worked_out('{{ "é1".encode("ascii", "xmlcharrefreplace").decode() }}') == "&#233;1"
    assert worked_out('{{ "é1".encode("ascii", errors="backslashreplace").decode() }}') == "\\xe91"
    for refused in ('"é".encode("ascii", "namereplace")', '"é".encode("ascii", errors="surrogateescape")'):
        with pytest.raises(ExpressionError, match="errors are one of strict, ignore"):
            worked_out("{{ " + refused + " }}")


def test_of_nothing_a_filter_chooses_nothing():
    """An API that writes null for an empty list: a workflow broke on the first quiet day."""
    for filter_ in ("select", "reject", "selectattr('a')", "rejectattr('a')", "selectattr('state', 'eq', 'paid')"):
        for nothing in (None, 0, False, "", []):
            assert worked_out("{{ json.orders|" + filter_ + "|list }}", json={"orders": nothing}) == []


def test_words_are_counted_a_piece_at_a_time(monkeypatch):
    text = "one two  three, čtyři-pět 6 " * 7
    for piece in range(1, 40):
        monkeypatch.setattr(filters, "PIECE", piece)
        assert worked_out("{{ json.t|wordcount }}", json={"t": text}) == 42


def test_a_text_is_split_as_far_as_asked():
    """What a split makes is asked for before: by the pieces it is asked for."""
    names = {"json": {"text": "a,b\n" * 2_000_000}}
    assert worked_out('{{ json.text.split(",", 1)|length }}', **names) == 2 == worked_out('{{ json.text.rsplit(sep=",", maxsplit=1)|length }}', **names)
    assert worked_out('{{ json.text.partition(",")[0] }}', **names) == "a"


CUSTOMERS = [{"id": number, "name": f"Žofie Nováková {number}", "email": f"z{number}@example.com", "tags": ["a", "b"], "paid": 12.5}
             for number in range(75_000)]  # 8.6 MB as JSON
PAIRS = [[14, 50]] * 1_250_000  # 10 MB of it


def test_a_large_list_goes_into_a_text(monkeypatch):
    """Forty bytes were asked for each letter, in case all of them were emojis written as Python writes one."""
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", limits.EVALUATION_SECONDS * slower())
    names = {"json": {"body": CUSTOMERS, "ids": list(range(300_000))}}
    for source in ('{{ "Answer: " ~ json.body }}', "{{ json.body|string }}", "{{ json.body|e }}", "{{ '%s' % (json.body,) }}", "{{ '{}'.format(json.body) }}"):
        assert "Žofie Nováková 5" in worked_out(source, **names)[:2000].replace("&#x27;", "'"), source
    for source in ("{{ json.ids|join(',') }}", "{{ ','.join(json.ids|map('string')) }}"):
        assert worked_out(source, **names).endswith(",299999")


@pytest.mark.parametrize("body", [CUSTOMERS, PAIRS], ids=["customers", "pairs"])
def test_an_answer_as_large_as_a_call_may_bring_goes_through(body, monkeypatch):
    """HTTP Request takes 10 MB; an answer of 8 was refused in an expression."""
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", limits.EVALUATION_SECONDS * slower())
    names = {"json": {"body": body}}
    assert len(worked_out("{{ json.body }}", **names)) == len(body)
    wrapped = worked_out('{"data": {{ json.body|tojson }}}', **names)
    assert wrapped.startswith('{"data": [') and len(wrapped) > 8_000_000
    assert worked_out('{"data": {{ json.body }}}', **names)[:10] == '{"data": ['
    assert len(worked_out("{{ {'data': json.body} }}", **names)["data"]) == len(body)


def test_a_wait_is_no_work_of_an_expression(monkeypatch):
    """The variables of the project are read as an expression asks for them: a database that answered late was "takes
    longer than 5 s" of the expression."""
    class Late(sandbox.SafeMapping):
        __slots__ = ()

        def __getitem__(self, _name):
            time.sleep(0.5)
            return "eu"

        def __iter__(self):
            return iter(("region",))

        def __len__(self):
            return 1

    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 0.3)
    monkeypatch.setattr(limits, "PATTERNS_SECONDS", 0.3)
    assert worked_out("{{ vars.region }}-{{ regex_replace(vars.region, 'e', 'E') }}", vars=Late()) == "eu-Eu"


def test_a_long_evaluation_ends(monkeypatch):
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 0.2)
    with pytest.raises(ExpressionError, match="takes longer than"):
        worked_out('{{ range(100000)|select("in", range(100000)|list)|list|length }}')


def test_the_clock_is_looked_at_where_numbers_are_made(monkeypatch):
    monkeypatch.setattr(limits, "EVALUATION_SECONDS", 0.002)
    with pytest.raises(ExpressionError, match="takes longer"):
        worked_out("{{ 7 | times(3) }}" * 4000)


def test_what_may_be_called_is_a_list():
    """A method is added here only after a look at what it costs with a long text."""
    named = {kind.__name__: sorted(names) for kind, names in sandbox.METHODS.items()}
    assert set(named) == {"str", "bytes", "int", "float", "list", "tuple", "dict", "date", "datetime", "time", "timedelta",
                          "timezone"}
    assert not {"format", "format_map", "maketrans"} & set(named["str"])
    assert named["bytes"] == ["decode", "hex"] and named["int"] == ["bit_count", "bit_length"]
    assert named["dict"] == ["copy", "get", "items", "keys", "values"] and named["list"] == ["copy", "count", "index"]
    for kind, names in {**sandbox.METHODS, **sandbox.MAKERS}.items():
        assert all(callable(getattr(kind, name)) for name in names), kind  # each is there
    # as JavaScript names them (engine/habits.py): the same methods, and a few functions of its own
    assert set(habits.SAME.values()) <= sandbox.METHODS[str] and not set(habits.SAME) & sandbox.METHODS[str]
    assert {kind.__name__: " ".join(sorted(names)) for kind, names in habits.OWN.items()} == {
        "str": "at charAt concat includes slice substring toString", "bool": "toString", "int": "toFixed toString", "float": "toFixed toString",
        **dict.fromkeys(("list", "tuple"), "at concat first includes indexOf join last pop reverse shift slice sort")}
    filters = set(sandbox.FlowyardSandbox().filters)
    assert filters == set(FILTERS) - {"batch", "slice"} | OWN | {"shell_quote", "number", "text", "fromjson", "decimals", "stringify", "inside_quotes"} | set(changes.FILTERS)
    assert set(sandbox.FlowyardSandbox().tests) == {*TESTS, "alike"}


def test_what_people_write_goes_on():
    names = {"json": {"pages": [{"rows": [1, 2]}, {"rows": [3]}], "name": "Ada & Bob", "text": " a  b \n", "n": 5,
                      "html": "<!-- x --><p>Tom &amp; <b>Ann</b></p><br>", "csv": "x;y\n" * 20_000}}
    for source, expected in (
            ("{{ json.pages|sum('rows', []) }}", [1, 2, 3]), ("{{ json.pages|map(attribute='rows')|sum(start=[]) }}", [1, 2, 3]),
            ("{{ [1, 2.5]|sum }}", 3.5), ("{{ [{'a': 1}, {'a': 2}]|sum(attribute='a') }}", 3),
            ("{{ 'Total: {}, {:>4}'.format(json.n, 'x') }}", "Total: 5,    x"), ("{{ '%s: %05.1f' % ('a', 2) }}", "a: 002.0"),
            ("{{ json.name ~ ' ' ~ json.n ~ none ~ json.missing }}", "Ada & Bob 5"), ("{{ json.name + '!' }}", "Ada & Bob!"),
            ("{{ json.text|trim }}", "a  b"), ("{{ json.text.strip(' \\n') }}", "a  b"), ("{{ 'a.b.c'.rsplit('.', 1) }}", ["a.b", "c"]),
            ("{{ json.html|striptags }}", "Tom & Ann"), ("{{ '<a> 1 < 2'|striptags }}", "1 < 2"),
            ("{{ json.csv.split('\\n')|length }}", 20_001), ("{{ [3, 1]|sort }}", [1, 3]), ("{{ [1, 1, 2]|unique }}", [1, 2]),
            ("{{ 3.14159|round(2) }}", 3.14), ("{{ '42'|int + 1 }}", 43), ("{{ 'ff'|int(0, 16) }}", 255),
            ("{{ 'one two three'|wordcount > 2 }}", True), ("{{ 'one two'|wordcount + 1 }}", 3), ("{{ 'a b'[2:] }}", "b"),
            ("{{ [1, 2, 3][::-1] }}", [3, 2, 1]), ("{{ 'PÅ™'.encode(errors='ignore')|length }}", 6), ("{{ [1, 2, 3][1:][0] }}", 2),
            ("{{ 'see https://a.example/b'|urlize }}", 'see <a href="https://a.example/b" rel="noopener">https://a.example/b</a>'),
            ("{{ {'id': 'x', 'n': 1}|xmlattr }}", ' id="x" n="1"'), ("{{ {'b': [1]}|pprint }}", "{'b': [1]}"),
            ("{{ 'one two three'|wordwrap(7) }}", "one two\nthree"), ("{{ 'x\\n\\ny'|indent(2) }}", "x\n\n  y"),
            ("{{ 'PÅ™'.encode('latin-1', 'ignore')|length }}", 2), ("{{ 'ab'.encode().hex() }}", "6162"),
            ("{{ json.name.encode('utf-8').decode('utf-8') }}", "Ada & Bob"), ("{{ {'b': 1, 'a': 2}|dictsort }}", [["a", 2], ["b", 1]]),
            ("{{ (json.pages|groupby('rows'))|length }}", 2), ("{{ 'ab' in json.name }}", False), ("{{ 'a' * 3 }}", "aaa"),
            ("{{ 'Žluť'.translate(''.maketrans('Žť', 'Zt')) }}", "Zlut"), ("{{ 'abc'.translate({97: 'A', 98: none}) }}", "Ac"),
            ("{{ '{name}!'.format_map(json) }}", "Ada & Bob!")):
        assert worked_out(source, **names) == expected, source


def test_what_is_gone_through_once_is_a_list():
    """<generator object …> stood in the data, and a condition compared with that."""
    names = {"json": {"orders": [{"id": 1, "state": "paid"}, {"id": 2, "state": "failed"}], "k": {"a": 1}}}
    for source, expected in (("{{ json.orders | map(attribute='id') }}", [1, 2]), ("{{ json.orders | reverse }}", [
            {"id": 2, "state": "failed"}, {"id": 1, "state": "paid"}]), ("{{ json.k.keys() }}", ["a"]), ("{{ json.k.items() }}", [["a", 1]]),
            ("{{ json.orders | selectattr('state', 'eq', 'paid') }}", [{"id": 1, "state": "paid"}]),
            ("{{ {'ids': json.orders | map(attribute='id')} }}", {"ids": [1, 2]}),
            ("ids: {{ json.orders | map(attribute='id') }}", "ids: [1, 2]")):
        assert worked_out(source, **names) == expected, source


def test_json_as_text_is_a_plain_text():
    """Jinja's own is one for HTML: what was put to it was escaped, in the steps after too, and otherwise after a reload."""
    names = {"json": {"o": {"name": "Tom & Jerry's", "n": 1}}}
    made = worked_out("{{ json.o|tojson }}", **names)
    assert type(made) is str and json.loads(made) == names["json"]["o"] and "Tom & Jerry" in made
    assert worked_out("{{ json.o|tojson + ' <- from A & B' }}", **names).endswith("} <- from A & B")
    assert worked_out("""{{ (json.o|tojson).replace('"', "`") }}""", **names) == "{`n`: 1, `name`: `Tom & Jerry\\u0027s`}"
    assert type(worked_out("{{ '<b>'|e }}")) is str and worked_out("{{ ('<b>'|e) + '<i>' }}") == "&lt;b&gt;<i>"


def test_json_between_quotes_of_a_command_stays_there():
    """'{{ json|tojson }}' in a command or a query: until 1.2.2 no data could end those quotes, by luck of Jinja's own; the
    apostrophe of O'Brien broke the command, and what a stranger sent ran (review of the audit's changes)."""
    import shlex

    sent = {"name": "Ada'; echo THIS RAN; echo '", "b": 1, "a": 2}
    made = worked_out("curl -d '{{ json|tojson }}' https://a.example", json=sent)
    assert shlex.split(made)[2] == made.split("'")[1] and json.loads(shlex.split(made)[2]) == sent
    assert list(json.loads(worked_out("{{ json|tojson }}", json=sent))) == ["a", "b", "name"]  # as before: two equal objects, one text


def test_a_filter_gives_what_jinja_s_gives():
    """The type of each result (|wordcount gave a text, so every comparison with it broke)."""
    from jinja2 import Environment

    jinja, ours = Environment(), sandbox.FlowyardSandbox()
    names = {"text": "Tom & <b>Ann</b> see https://a.example", "numbers": [3, 1, 2], "rows": [{"k": 1, "v": "a"}, {"k": 1, "v": "b"}],
             "n": 3.7, "o": {"b": 1, "a": 2}}
    asked = {"abs": "n|abs", "attr": "o|attr('x')", "center": "text|center(50)", "default": "none|default(1)",
             "dictsort": "o|dictsort", "filesizeformat": "n|filesizeformat", "first": "numbers|first", "format": "'%s'|format(n)",
             "groupby": "rows|groupby('k')", "int": "n|int", "float": "n|float", "items": "o|items", "join": "numbers|join('-')",
             "last": "numbers|last", "length": "text|length", "list": "text|list", "map": "rows|map(attribute='v')", "max": "numbers|max",
             "min": "numbers|min", "reject": "numbers|reject('odd')", "rejectattr": "rows|rejectattr('k')", "replace": "text|replace('T', 'P')",
             "reverse": "numbers|reverse", "round": "n|round", "select": "numbers|select('odd')", "selectattr": "rows|selectattr('k')",
             "sort": "numbers|sort", "string": "n|string", "sum": "numbers|sum", "title": "text|title",
             "trim": "text|trim", "truncate": "text|truncate(9)", "unique": "numbers|unique", "upper": "text|upper", "lower": "text|lower",
             "capitalize": "text|capitalize", "urlencode": "text|urlencode", "wordcount": "text|wordcount", "wordwrap": "text|wordwrap(9)",
             "indent": "text|indent", "urlize": "text|urlize", "xmlattr": "o|xmlattr", "pprint": "o|pprint", "striptags": "text|striptags"}
    known = {"count": "length", "d": "default", "e": "escape", "escape": "escape", "forceescape": "escape", "random": "", "safe": "string",
             "tojson": "", "number": "", "text": "", "fromjson": "", "decimals": "", "stringify": "", "inside_quotes": ""}
    assert set(asked) | set(known) | {"shell_quote", *OWN, *changes.FILTERS} == set(ours.filters)
    for name, source in asked.items():
        given, expected = (env.compile_expression(source, undefined_to_none=False)(**names) for env in (ours, jinja))
        if hasattr(expected, "__next__"):
            given, expected = list(given), list(expected)
        assert isinstance(given, type(expected)) or isinstance(expected, str) and isinstance(given, str), (name, given, expected)
        if name not in ("groupby", "attr"):
            assert given == expected, name


def test_a_chain_of_filters_is_compiled_in_no_time():
    """By the third power of its length: 400 characters took two seconds, a field of them a minute."""
    began = time.thread_time()
    default_engine.env.from_string(("{{ json" + "|e" * 190 + " }}") * 20)
    assert time.thread_time() - began < 1 * slower()


def test_nothing_is_worked_out_and_kept_when_a_text_is_compiled():
    """A megabyte made of 125 characters stayed in the compiled text, one for each such text: 2 GB of a full cache."""
    source = '{{ "a"|center(9000) }}'
    for text in (source, "x" + source):
        assert len(default_engine.env.compile(text, raw=True)) < 3000 and "a".center(9000) in worked_out(text)
    assert worked_out('x{{ "a" }}{{ 1 }}{{ none }}{{ true }}') == "xa1true"


def test_a_text_of_too_many_expressions_is_refused_in_words():
    """A hundred thousand of them took 1.6 GB to compile."""
    for source in ("{{ json.s }}" * 5001, "{{ '" + "a" * 100_000 + "' }}"):
        began = time.thread_time()
        with pytest.raises(ExpressionError, match="at most 5000 expressions, of 100000 characters"):
            worked_out(source, json={"s": "a"})
        assert time.thread_time() - began < 0.5 * slower()
    assert worked_out("{{ json.s }}" * 5000, json={"s": "a"}) == "a" * 5000
    assert worked_out("x" * 1_000_000 + "{{ json.s }}", json={"s": "a"}).endswith("xa")


def test_what_is_kept_of_compiled_texts_is_bounded_by_their_letters(monkeypatch):
    """Two thousand texts of ten thousand characters each kept 800 MB."""
    monkeypatch.setattr(expressions, "_CACHE_LETTERS", 1000)
    engine = expressions.ExpressionEngine()
    for number in range(1, 100):
        assert engine.evaluate("{{ 1 }}" + "x" * number, {}) == "1" + "x" * number
        assert sum(map(len, engine._cache)) == engine._letters <= 1000


def test_many_calls_are_compiled_in_time_with_their_number():
    """Each attribute was compared with every call before it."""
    def compiled(calls):
        began = time.thread_time()
        default_engine.env.from_string("{{ json.a.b() }}" * calls)
        return time.thread_time() - began

    assert compiled(9000) < 6 * min(compiled(3000), compiled(3000))


def test_an_expression_gives_a_copy():
    """Set fields wrote into the item's own object: other branches and steps before read the change."""
    item = {"customer": {"name": "Ada", "tags": ["a"]}}
    given = worked_out("{{ json.customer }}", json=item)
    given["name"], given["tags"][0] = "changed", "changed"
    assert item == {"customer": {"name": "Ada", "tags": ["a"]}}
    whole = worked_out("{{ {'all': json.customer.tags} }}", json=item)
    whole["all"].append("b")
    assert item["customer"]["tags"] == ["a"]


@pytest.mark.parametrize("source", ["{{ " + "(" * 80 + "1" + ")" * 80 + " }}", "{{ " + "9" * 4301 + " }}", "{{ " + "[" * 3000 + " }}",
                                    "{{ 1" + "+1" * 20_000 + " }}"])
def test_an_expression_python_does_not_read_is_said_as_any_other(source):
    with pytest.raises(ExpressionError, match="Syntax error|Error in"):
        worked_out(source)


def test_an_error_does_not_carry_the_data():
    """The words of some errors hold the whole value: 900 KB of it stood in the list of runs, for each run."""
    with pytest.raises(ExpressionError) as refused:
        worked_out("{{ now.fromisoformat(json.text) }}", json={"text": "x" * 900})
    assert len(str(refused.value)) < 600


# --- regular expressions -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("lines", [9_999, 10_000, 10_001, 100_000])
def test_a_text_splits_into_all_its_lines(lines):
    """At exactly 10 000 the split never ended and filled the memory."""
    assert len(patterns.split("x\n" * lines, "\n")) == lines + 1
    assert patterns.split("a1b2c", r"(\d)") == ["a", "1", "b", "2", "c"]


def test_more_matches_than_a_call_gives_are_said():
    assert len(patterns.extract_all("a" * 100_000, "a")) == 100_000
    for work in (lambda: patterns.extract_all("a" * 100_001, "a"), lambda: patterns.split("a" * 100_001, "a")):
        with pytest.raises(patterns.PatternFailed, match="100 000"):
            work()


@pytest.mark.parametrize("pattern", ["(?R)?a|b", "(a(?1)?b)", "(?P<x>a(?&x)?b)", "(?P<x>a(?P>x)?b)", r"\\(?R)"])
def test_a_pattern_that_calls_itself_is_refused(pattern):
    with pytest.raises(patterns.PatternFailed, match="calls itself"):
        patterns.test("a" * 1000, pattern)


def test_brackets_that_only_look_like_it_are_fine():
    assert patterns.test("(?R)", r"\(\?R\)") and patterns.test("ab", "(?:a)(?=b)") and patterns.test("ab", "(?i)A(?P<x>b)")
