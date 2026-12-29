# SPDX-License-Identifier: AGPL-3.0-or-later
"""Expressions of n8n worked out here (plan 89, task 8): each gives what JavaScript gives there, or it is said that it does not. What
JavaScript gives was worked out by hand."""
from __future__ import annotations

import json
import time

import pytest

from flowyard.engine.expressions import ExpressionError, default_engine
from flowyard.foreign.expressions import rewrite, rewrite_json
from tests._speed import slower

DATA = {"číslo": "5", "text": "Ada", "five": 5, "five_text": "5", "half": 2.5, "whole": 100.0, "nothing": None, "yes": True, "no": False, "zero": 0, "empty": "", "list": [1, 2], "deep": {"a b": "x", "n": "12.50"}}
CONTEXT = {"json": DATA, "binary": {}, "index": 1, "items": [DATA, {"five": 6}], "steps": {"Get": [{"id": 1}, {"id": 2}]}, "origin": {"Get": {"id": 2}, "Číst": {"id": 7}}, "workflow": {"name": "W"}, "execution": {"id": 3}, "vars": {}}


def worked(source):
    made, left = rewrite(source)
    assert not left, made
    return default_engine.evaluate(made, CONTEXT)


@pytest.mark.parametrize(("source", "gives"), [
    # texts added to whatever stands beside them
    ('={{ "Order " + $json.five }}', "Order 5"), ('={{ $json.five + " pieces" }}', "5 pieces"), ('={{ $json.five + $json.five + " pieces" }}', "10 pieces"),
    ('={{ "a" + $json.five + $json.five }}', "a55"), ("={{ 'Is ' + $json.yes + '.' }}", "Is true."), ('=Hi {{ "Mr " + $json.text }}!', "Hi Mr Ada!"), ('={{ "{{" + $json.five }}', "{{5"),
    ('={{ ("a" + $json.five).toUpperCase() }}', "A5"), ('={{ { "a": "x" + $json.five } }}', {"a": "x5"}), ('={{ "a" + $json.five * 2 }}', "a10"), ('={{ $json.five + 1 }}', 6), ('={{ $json.text + $json.text }}', "AdaAda"),
    ('={{ $json.text + ("-" + $json.five) }}', "Ada-5"), ('={{ $json.five > 4 && "a" + $json.five == "a5" }}', True), ('={{ "a, b".split(", ")[1] + "!" }}', "b!"),
    # numbers written as texts
    ("={{ $json.five_text * 2 }}", 10), ("={{ 2 * $json.five_text }}", 10), ("={{ $json.deep.n * 2 }}", 25), ("={{ $json.five_text - 1 }}", 4), ("={{ $json.five / 2 }}", 2.5), ("=n {{ $json.five_text * 4 / 2 }}", "n 10"),
    ("={{ $json.half * 2 }}", 5), ("={{ $json.five % 2 == 0 }}", False), ("={{ $json.five_text % 5 ? 'odd' : 'even' }}", "even"), ("={{ $itemIndex % 2 }}", 1), ("={{ 2 ** 3 ** 2 }}", 512), ("={{ ($json.five + 1) * 1.5 }}", 9), ('={{ $json["five_text"] * $json["five"] }}', 25),
    # what is the same
    ("={{ $json.five == '5' }}", True), ("={{ $json.five_text == 5 }}", True), ("={{ $json.five === '5' }}", False), ("={{ $json.five_text === 5 }}", False), ("={{ $json.whole == 100 }}", True), ("={{ $json.whole == '100' }}", True),
    ("={{ $json.five != '5' }}", False), ("={{ $json.five != '6' }}", True), ("={{ '5' == $json.five }}", True), ("={{ $json.five == $json.five_text }}", True), ("={{ $json.five != $json.five_text }}", False),
    ("={{ $json.empty == '5' }}", False), ("={{ $json.missing == '5' }}", False), ("={{ $json.text == 'Ada' }}", True), ("={{ $json.five == '5' && $json.no }}", False), ("={{ $json.five == 5.5 }}", False),
    # nothing
    ("={{ $json.nothing === null }}", True), ("={{ $json.nothing == null }}", True), ("={{ $json.missing == null }}", True), ("={{ $json.missing === null }}", False), ("={{ $json.missing === undefined }}", True),
    ("={{ $json.missing == undefined }}", True), ("={{ $json.nothing === undefined }}", False), ("={{ $json.text !== null }}", True), ("={{ $json.nothing != null }}", False), ("={{ $json.missing !== undefined }}", False),
    ("={{ $json.empty == null }}", False), ("={{ $json.zero === null }}", False), ("={{ null == $json.nothing }}", True), ("={{ $json.nothing === null && $json.yes }}", True), ("={{ null }}", None),
    # objects
    ("={{ { id: $json.five, name: 'x' } }}", {"id": 5, "name": "x"}), ('={{ { "id": $json.five, b: { c: null, d: [1, true] } } }}', {"id": 5, "b": {"c": None, "d": [1, True]}}), ("={{ { a: 'b: c, d: e' } }}", {"a": "b: c, d: e"}),
    ("={{ [{ id: 1 }, { id: 2 }] }}", [{"id": 1}, {"id": 2}]),
    ("={{ $json.číslo * 2 }}", 10), ("={{ $json.číslo == 5 }}", True), ("={{ { název: $json.číslo } }}", {"název": "5"}), ("={{ $node.Číst.json.id }}", 7),
    # another step
    ("={{ $('Get').item.json.id }}", 2), ('={{ $node["Get"].json.id }}', 2), ('={{ $node["Get"].json["id"] }}', 2), ("={{ $node.Get.json.id }}", 2), ("={{ $('Get').first().json.id }}", 1), ("={{ $('Get').last().json.id }}", 2),
    ("={{ $('Get').all()[1].json.id }}", 2), ("={{ $('Get').all().length }}", 2), ("={{ $input.first().json.five }}", 5), ("={{ $input.all()[1].json.five }}", 6), ("={{ $itemIndex }}", 1),
    # methods
    ("={{ $json.text.toLowerCase().trim() }}", "ada"), ("={{ $json.text.startsWith('A') }}", True), ("={{ $json.text.endsWith('x') || $json.yes }}", True), ("={{ $json.list.length }}", 2),
    ("={{ $json.text.substring(1) }}", "da"), ("={{ $json.text.slice(-2) }}", "da"), ("={{ $json.text.replace('d', 'l') }}", "Ala"), ("={{ 'a-b-c'.replaceAll('-', $json.five) }}", "a5b5c"),
    ("={{ $json.text.includes('d') }}", True), ("={{ $json.list.includes(3) }}", False), ("={{ $json.text.indexOf('x') }}", -1), ("={{ $json.list.join('; ') }}", "1; 2"), ("={{ [null, true, 2.5].join() }}", ",true,2.5"),
    ("={{ $json.half.toFixed(2) }}", "2.50"), ("={{ $json.five_text.padStart(3, '0') }}", "005"), ("={{ $json.whole.toString() + '!' }}", "100!"),
    ("={{ 'a/b.pdf'.split('/').pop() }}", "b.pdf"), ("={{ 'a/b.pdf'.split('/').shift() + '!' }}", "a!"), ("={{ $json.list.pop() }}", 2), ("={{ $json.list.last() }}", 2), ("={{ $json.list.first() }}", 1),
    ("={{ 'a/b.pdf'.split('/').at(-1) }}", "b.pdf"), ("={{ $json.list.at(5) }}", None), ("={{ $json.text.at(0) }}", "A"), ("={{ $json.text.charAt(9) + '.' }}", "."), ("={{ $json.text.charAt(0).toLowerCase() }}", "a"),
    ("={{ 'a.b.c'.split('.').reverse().join('') }}", "cba"), ("={{ $json.text.concat('-', $json.five) }}", "Ada-5"), ("={{ $json.list.concat([3], 4) }}", [1, 2, 3, 4]), ("={{ 'a-b-c'.lastIndexOf('-') }}", 3), ("={{ $json.text.lastIndexOf('a') }}", 2), ("={{ $json.list.indexOf(2) }}", 1),
    ("={{ ' x '.trimStart() + '|' + ' x '.trimEnd() }}", "x | x"), ("={{ $json.list.concat([3]).length * 2 }}", 6),
    # functions
    ("={{ Math.round($json.half) }}", 3), ("={{ Math.round(-2.5) }}", -2), ("={{ Math.floor($json.half) + Math.ceil($json.half) }}", 5), ("={{ Math.max(1, $json.five_text) }}", 5), ("={{ Number($json.deep.n) }}", 12.5),
    ("={{ parseInt('7.9') }}", 7), ("={{ String($json.yes) }}", "true"), ("={{ encodeURIComponent('a/b c') }}", "a%2Fb%20c"), ("={{ JSON.parse('[1]')[0] }}", 1), ("={{ Object.keys($json.deep).length }}", 2),
    # a choice, a text with values in it
    ("={{ $json.five > 4 ? 'big' : 'small' }}", "big"), ("={{ $json.nothing ?? 'x' }}", "x"), ("={{ $json.zero ?? 'x' }}", 0), ("={{ `a ${ $json.five } b` }}", "a 5 b"), ("={{ $json.missing?.deep?.er }}", None),
    ("={{ $json.price ? $json.price * 2 : $json.five * 1.5 + ' EUR' }}", "7.5 EUR"), ("={{ $json.half * 2 + ' EUR' }}", "5 EUR"), ("={{ ($json.gone || '3') * 2 }}", 6), ("={{ '12 EUR'.split(' ')[0] * 2 }}", 24),
    ("={{ '\\/' + $json.text }}", "/Ada"), ("={{ '😀' }}", "😀"),
    # words that are no expression
    ("Dear {{name}}, {{ $json.a }}", "Dear {{name}}, {{ $json.a }}"), ("{{ x }}", "{{ x }}"), ("a {{ b", "a {{ b"), ("a {% b %} {# c #}", "a {% b %} {# c #}"), ("=a {% b %} {{ $json.five }} {# c #}", "a {% b %} 5 {# c #}"),
    ("=a {{ $json.five }} {{ b", "a 5 {{ b"), ("=no expression", "no expression"), ("= a", " a")])
def test_what_it_gives_there(source, gives):
    found = worked(source)
    assert found == gives and type(found) in (type(gives), int, float), rewrite(source)


@pytest.mark.parametrize("source", [
    "={{ $json.text.isEmail() }}", "={{ someone }}", "={{ { id, name } }}", "={{ { ...$json, a: 1 } }}",
    "={{ $json.list.map(one => one.id) }}", "={{ $json.text.split() }}", "={{ $json.list.sort() }}", "={{ $json.text.charAt('0') }}", "={{ $json.text.split('/').pop(0) }}", "={{ $now.toFormat('yyyy') }}", "={{ $json.a + }}", "={{ $json.five % 3 }}", "={{ $json.text.split(' ', 1) }}", "={{ $json.text.endsWith('a', 2) }}", "={{ $json.list[$json.zero - 1] }}", "={{ !$json }}", "={{ $json.text.replace(/a/g, 'b') }}", "={{ (1, 2 }}", "={{ $vars.a }}",
    "={{ $execution.mode }}", "={{ $('Get').params.a }}", "={{ $json.text.length() }}", "={{ this.x }}", "={{ $json.a instanceof Date }}", "={{ 'it }}", "={{ $json.five_text++ }}", "={{ NaN }}"])
def test_what_is_left_is_said(source):
    assert rewrite(source)[1], rewrite(source)


@pytest.mark.parametrize("source", ["={{ $json.text * 2 }}", "={{ $json.text - 1 }}", "={{ $json.five + $json.five_text }}", "={{ $json.five.pop() }}", "={{ $json.text.last() }}",
                                    "={{ $json.text.reverse() }}", "={{ $json.list.lastIndexOf('a') }}", "={{ $json.missing.split('/').pop() }}"])
def test_what_is_no_number_or_no_list_stops_the_run(source):
    with pytest.raises(ExpressionError):
        worked(source)


def test_a_body_of_json_keeps_its_texts_apart():
    """There each {{ }} is written into the text; here each text of the body is worked out by itself."""
    made, _left = rewrite_json('={ "a": "{{ "Mr \\"" + $json.text }}", "n": {{ $json.five * 2 }} }')
    assert default_engine.evaluate(made, CONTEXT) == {"a": 'Mr "Ada', "n": 10}


@pytest.mark.parametrize("odd", ["+" * 1_900_000, '"a"+' * 470_000, "1" * 1_900_000, "$json.a*" * 230_000, "$json.a==" * 210_000, "{a:" * 600_000, "(" * 1_900_000, "$json" + ".a" * 900_000, "null==" * 300_000, "a," * 900_000,
                                 "}} {{ a" * 260_000, "}} {% " * 300_000, "$json.a - " * 190_000, "$('a').item.json+" * 110_000, "1+(" * 600_000])
def test_a_long_one_takes_no_time(odd):
    began = time.monotonic()
    rewrite("={{ " + odd + " }}")
    rewrite("={{ { " + odd + " } }}")
    assert time.monotonic() - began < 6 * slower()


@pytest.mark.parametrize("odd", ['{{ $json.a }}"' + '\\"' * 900_000, '{{ $json.a }}"' + "\\" * 1_800_001, '{{ $json.a }}' + '"' * 1_800_001, '"a"' * 600_000 + "{{ $json.a }}", "[" + "{{ $json.a }}," * 130_000 + "1]",
                                 '["' + "{{ $json.a }} " * 130_000 + '"]', "{{ '[' + $json.a + '" + '\\"' * 4_000 + "' }}", "[" * 1_900_000, '{"a":' * 380_000])
def test_a_long_body_takes_no_time(odd):
    began = time.monotonic()
    try:
        rewrite_json("=" + odd)
    except ValueError:  # no JSON
        pass
    assert time.monotonic() - began < 6 * slower()


def test_the_file_of_a_stranger_is_never_worked_out_while_it_is_read():
    assert json.dumps(rewrite("={{ range(10 ** 9) | list }}"))
