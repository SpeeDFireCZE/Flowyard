// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { readPieces, readValue, writePieces, writeValue } from "./chain.js";

const input = (...path) => ({ from: "input", path });
const call = (name, ...args) => ({ name, args });
const value = (source, calls = [], more = {}) => ({ source, calls, before: "", after: "", ...more });

describe("a value written and read", () => {
  const cases = [
    ["plain text", value({ from: "text", text: "plain text" })],
    ["", value({ from: "text", text: "" })],
    ["{{ json.url }}", value(input("url"))],
    ["{{ json.customer.email }}", value(input("customer", "email"))],
    ['{{ json["unit price"]["it\'s"].x }}', value(input("unit price", "it's", "x"))],
    ['{{ json.rows[0].id }}', value(input("rows", 0, "id"))],
    ["{{ json.box.length }}", value(input("box", "length"))], // a field, or how long it is: as the data have it, so it is left as it stands
    ["{{ json.box.length.x }}", value(input("box", "length", "x"))],
    ["{{ json }}", value({ from: "item" })],
    ["{{ json.a | if_empty(123456789012345678) }}", value(input("a"), [call("if_empty", { number: "123456789012345678" })])],
    ["{{ json.a | times(-0.1234567890123456789) }}", value(input("a"), [call("times", { number: "-0.1234567890123456789" })])],
    ['{{ origin["Get \\"it\\""].id }}', value({ from: "step", step: 'Get "it"', reader: "origin", path: ["id"] })],
    ['{{ steps["Get"][0].a["b c"] }}', value({ from: "step", step: "Get", reader: "steps", path: ["a", "b c"] })],
    ["{{ vars.region }}", value({ from: "variable", path: ["region"] })],
    ["{{ now }}", value({ from: "now" })],
    ["{{ binary.photo.name }}", value({ from: "other", path: ["binary", "photo", "name"] })],
    ['{{ json.url | split("/") | last }}', value(input("url"), [call("split", "/"), call("last")])],
    ['{{ "a,b" | split(",") | at(-1) }}', value({ from: "text", text: "a,b" }, [call("split", ","), call("at", -1)])],
    ['{{ json.a | if_empty("x") | times(1.21) | plus(json["my price"]) }}',
      value(input("a"), [call("if_empty", "x"), call("times", 1.21), call("plus", { from: "input", path: ["my price"] })])],
    ['{{ json.rows | sort(reverse=true, attribute="x") }}', value(input("rows"), [{ name: "sort", args: [], named: { reverse: true, attribute: "x" } }])],
    ["Invoice {{ json.id }}.pdf", value(input("id"), [], { before: "Invoice ", after: ".pdf" })],
  ];
  it.each(cases)("%s", (text, expected) => {
    expect(readValue(text)).toEqual(expected);
    expect(writeValue(expected)).toBe(text);
  });
});

it("a text of any letters stands in it whole", () => {
  const odd = ['say "hi"', "it's", "back\\slash", "\\d+\\n", "two\nlines\ttab", "{{ x }}", "}}{{", "{% if %}", "{# c #}", "Žluťoučký 😀 \u2028 \u0007", "\\u0041", "%s", " ", "\\", '\\"', "{", "}"];
  for (const text of odd) {
    const made = value(input("a"), [call("replace", text, text + text), call("wrap", "", text)]);
    expect(readValue(writeValue(made)), text).toEqual(made);
    const own = value({ from: "text", text }, [call("upper")]);
    expect(readValue(writeValue(own)), text).toEqual(own);
    const named = value(input(text, "x"));
    expect(readValue(writeValue(named)), text).toEqual(named);
    const step = value({ from: "step", step: text, reader: "origin", path: [text] });
    expect(readValue(writeValue(step)), text).toEqual(step);
  }
});

it("a text of one's own stays a text, one with braces goes into quotes", () => {
  expect(writeValue(value({ from: "text", text: 'a "b"' }))).toBe('a "b"');
  expect(writeValue(value({ from: "text", text: "a {{ b }}" }))).toBe('{{ "a {\\u007b b }\\u007d" }}');
  expect(readValue('{{ "a {\\u007b b }\\u007d" }}')).toEqual(value({ from: "text", text: "a {{ b }}" }));
});

// What the template would lose or read as its own goes into the filter
it.each([[" ", ""], ["", " \n"], ["", "x\n"], ["{", ""], ["a {{ b", ""], ["", "{% x"], ["{#", "!"]])("texts around it that a template would not keep: %j %j", (before, after) => {
  const text = writeValue(value(input("a"), [], { before, after }));
  expect(text).toMatch(/\| wrap\(/);
  expect(readValue(text).calls).toEqual([call("wrap", before, after)]);
});

// What people and the import write for the same
it.each([
  ["{{ json.url.split('/').pop() }}", '{{ json.url | split("/") | last }}'],
  ["{{json.url.split('/')[-1]}}", '{{ json.url | split("/") | at(-1) }}'],
  ["{{ (json.url | split('/'))[2] }}", '{{ json.url | split("/") | at(2) }}'],
  ["{{ json.url.split('/') | last }}", '{{ json.url | split("/") | last }}'],
  ["{{ json.url.split('/').shift().toUpperCase() }}", '{{ json.url | split("/") | first | upper }}'],
  ["{{ json.name.trim().toLowerCase() }}", "{{ json.name | trim | lower }}"],
  ["{{ json.name.strip().capitalize() }}", "{{ json.name | trim | capitalize }}"],
  ["{{ json.price * 1.50 }}", "{{ json.price | times(1.5) }}"],
  ["{{ json.name[0:5] }}", "{{ json.name | cut(0, 5) }}"],
  ["{{ json.name[-3:] }}", "{{ json.name | cut(-3) }}"],
  ["{{ json.name[:5] }}", "{{ json.name | cut(0, 5) }}"],
  ["{{ json.name.slice(1, 4) }}", "{{ json.name | cut(1, 4) }}"],
  ["{{ json.name.replaceAll('a', \"b\") }}", '{{ json.name | replace("a", "b") }}'],
  ["{{ json.id.padStart(5, '0') }}", '{{ json.id | pad(5, "0") }}'],
  ["{{ json.price.toFixed(2) }}", "{{ json.price | decimals(2) }}"],
  ["{{ json.tags.join(', ') }}", '{{ json.tags | join(", ") }}'],
  ["{{ json.tags.length }}", "{{ json.tags.length }}"],
  ["{{ json.url.split('/').length }}", '{{ json.url | split("/") | length }}'],
  ["{{ json['length'] }}", "{{ json.length }}"],
  ["{{ json.rows[0].get('id') }}", '{{ json.rows[0] | at("id") }}'],
  ["{{ (json.body | fromjson).order.id }}", '{{ json.body | fromjson | at("order") | at("id") }}'],
  ["{{ json.price * 1.21 }}", "{{ json.price | times(1.21) }}"],
  ["{{ json.price|number * 2 }}", "{{ json.price | number | times(2) }}"],
  ["{{ json.price * json.count }}", "{{ json.price | times(json.count) }}"],
  ["{{ json.price * 2 - 1 }}", "{{ json.price | times(2) | minus(1) }}"],
  ["{{ json.a or 'x' }}", '{{ json.a | default("x", true) }}'],
  ["{{ 'No. ' ~ json.id ~ '!' }}", "No. {{ json.id }}!"],
  ["{{ json.first_name ~ '!' }}", "{{ json.first_name }}!"],
  ["{{ ('No. ' ~ json.id) | upper }}", '{{ json.id | wrap("No. ", "") | upper }}'],
  ["{{ ('No. ' ~ json.id|text) or 'x' }}", '{{ json.id | wrap("No. ", "") | default("x", true) }}'],
  ["{{ 'No. ' + json.id }}", "No. {{ json.id }}"],
  ["{{ json.id + '.pdf' }}", "{{ json.id }}.pdf"],
  ["{{ ('a' ~ 'b') | upper }}", '{{ "ab" | upper }}'],
  ["{{ 5 }}", '{{ "5" | amount }}'],
  ["{{ json['a'].b }}", "{{ json.a.b }}"],
  ["{{ json.číslo }}", '{{ json["číslo"] }}'],
])("%s", (theirs, ours) => {
  expect(writeValue(readValue(theirs))).toBe(ours);
});

it.each([
  "{{ json.a }}{{ json.b }}", "{{ json.a", "{{ }}", "{{ json.a + json.b }}", "{{ json.a == 1 }}", "{{ 'x' if json.a else 'y' }}", "{{ not json.a }}", "{{ json.a.foo() }}", "{{ foo(json.a) }}",
  "{{ [json.a] }}", "{{ {'a': 1} }}", "{{ json.a | first.x }}", "{{ json.a | first[0] }}", "{{ json.a + 1 * 2 }}", "{{ json.a ~ json.b }}", "{{ json.a | split(json.b | upper) }}", "{{ json[json.a] }}", "{{- json.a -}}",
  "{% if x %}{{ json.a }}", "{# c #}{{ json.a }}", "{{ json.a | split('/' }}", "{{ json.a | split(by='/', by='x') }}", "{{ json.a | }}", "{{ json.a..b }}", "{{ json.a b }}", "{{ -json.a }}", "{{ 'a\\101' }}", "{{ (json.a }}", "{{ json.a) }}",
  "{{ json.price * json.gone | number(0) }}", "{{ now.year }}", "{{ now.isoformat() }}", "{{ 'a'.b }}", "{{ 'a'[0] }}", "{{ json.name.title() }}", "{{ vars | stringify }}", '{{ origin["Get"] }}', "{{ json.a | if_empty(json) }}", "{{ json.a.split() }}", "{{ json.a.pop(3) }}", "{{ now() }}",
])("cannot be read: %s", (text) => {
  expect(readValue(text)).toBeNull();
});

describe("a text of several values (plan 92)", () => {
  const [a, b] = [{ source: input("a"), calls: [] }, { source: input("b"), calls: [] }];
  it.each([
    ["plain", ["plain"]],
    ["", []],
    ["{{ json.a }}", [a]],
    [" {{ json.a }} ", [a]], // blanks alone around the only one are nothing (expressions.py)
    ["{{ json.a }}{{ json.b }}", [a, b]],
    [" {{ json.a }}{{ json.b }} ", [" ", a, b, " "]],
    ["Hi {{ json.a }},\n{{ json.b | upper }}!", ["Hi ", a, ",\n", { source: input("b"), calls: [call("upper")] }, "!"]],
    ['{{ json.a }}{{ "{\\u007b" }} {{ json.b }}', [a, "{{ ", b]],
    ['{{ json.a ~ " " ~ json.b }}', [a, " ", b]],
    ['{{ json.a|text ~ " " ~ json.b|text }}', [a, " ", b]], // as the import from n8n writes it
    ['{{ json.a + " " + json.b }}', [a, " ", b]],
    ['{{ "x" + json.a + json.b }}', ["x", a, b]],
    ['{{ "x" ~ json.a * 2 }}-{{ json.b }}', ["x", { source: input("a"), calls: [call("times", 2)] }, "-", b]],
    ['{{ json.a ~ "" ~ json.b }}', [a, b]],
    // a chain gives a text, also of one value: (5 ~ "") | length is 1
    ['{{ json.a ~ "" }}', [{ source: input("a"), calls: [call("text")] }]],
    ['{{ "" + json.a|text }}', [{ source: input("a"), calls: [call("text")] }]],
    ['{{ (json.a ~ "") | length }}', [{ source: input("a"), calls: [call("text"), call("length")] }]],
  ])("%j", (text, pieces) => {
    expect(readPieces(text)).toEqual(pieces);
    expect(readPieces(writePieces(pieces))).toEqual(pieces);
  });
  it("as people write it, where the texts can stand", () => {
    expect(writePieces([a, " ", b])).toBe("{{ json.a }} {{ json.b }}");
    expect(writePieces(["Hi ", a, "", b, ".\n"])).toBe('Hi {{ json.a }}{{ json.b }}{{ ".\\n" }}'); // a template loses its last line end
    expect(writePieces([a, "{", b])).toBe('{{ json.a }}{{ "{" }}{{ json.b }}');
    expect(writePieces(["{", a, b, "}"])).toBe('{{ "{" }}{{ json.a }}{{ json.b }}}');
    expect(writePieces([a, "x\r\ny", b])).toBe('{{ json.a }}{{ "x\\r\\ny" }}{{ json.b }}'); // it makes \n of these
    expect(writePieces([" ", a])).toBe('{{ json.a | wrap(" ", "") }}'); // the only one gives a text then, not what it is
  });
  it("a text of any letters stands between them whole", () => {
    for (const text of ['say "hi"', "back\\slash", "two\nlines\ttab", "{{ x }}", "}}{{", "{% if %}", "{# c #}", "Žluťoučký 😀 \u2028 \u0007", " ", "\n", "\r", "{", "}", "a{", "%", "#}"]) {
      const pieces = [text, a, text, b, text];
      expect(readPieces(writePieces(pieces)), text).toEqual(pieces);
    }
  });
  it.each(["{{ (json.a ~ json.b) | upper }}", "{{ json.a + json.b }}", "{{ json.a ~ 'x' + json.b }}", "{{ json.a - 1 ~ 'x' }}", "{{ json.a ~ json.b or 'x' }}", "{{ json.a }}{% if x %}", "{{ json.a }}{# c #}{{ json.b }}", "{{ json.a }}{{ json.b",
    "{{ json.a }}{{ 'x' if json.a }}", "{{ json.a + 'x' - 1 }}", "{{ json.a }} {{ }}", "{{ json.a }}{{ vars }}"])("cannot be read: %s", (text) => {
    expect(readPieces(text)).toBeNull();
  });
});

it("takes no time with a long or hostile text", () => {
  const began = performance.now();
  for (const text of ["{{ " + "(".repeat(50_000), "{{ json" + ".a".repeat(50_000) + " }}", "{{ json.a" + " | first".repeat(20_000) + " }}", "{{ '" + "\\'".repeat(50_000), "{{ " + "'a' ~ ".repeat(20_000) + " }}", "{{ json.a }}" + "{".repeat(100_000),
    "{{ " + "-".repeat(50_000), "{{ json.a" + "[0".repeat(30_000), "{{ json.a | f(" + "1,".repeat(30_000), "{{ json.a }}".repeat(800), "{{ '".repeat(3000), "}}{{".repeat(2500)]) {
    readValue(text);
    readPieces(text);
  }
  expect(performance.now() - began).toBeLessThan(1500);
});
