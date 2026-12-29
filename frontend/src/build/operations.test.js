// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import cases from "./operations.cases.json";
import { GROUPS, OPERATIONS, emptyOf, groupsFor, operation, problemsOf, readBuild, readParts, shownSettings, writeBuild, writeParts } from "./operations.js";

const V = { from: "input", path: ["v"] };
const change = (id, settings = {}) => ({ id, settings: { ...emptyOf(id).settings, ...settings } });

describe("each change is written and read back", () => {
  it.each(cases.changes.map((one) => [one.id, one.expression, one]))("%s: %s", (_id, _expression, { id, settings, expression }) => {
    const build = { source: V, changes: [change(id, settings)] };
    expect(problemsOf(build.changes[0])).toEqual({});
    expect(writeBuild(build)).toBe(expression);
    expect(readBuild(expression)).toEqual(build);
  });
  it("there is a case for every change, and for every choice of each", () => {
    expect(new Set(cases.changes.map((one) => one.id))).toEqual(new Set(OPERATIONS.map((one) => one.id)));
    for (const one of OPERATIONS) {
      for (const setting of one.settings.filter((some) => some.kind === "choice")) {
        const used = new Set(cases.changes.filter((some) => some.id === one.id).map((some) => some.settings[setting.name]));
        for (const [value] of setting.choices) expect(used, `${one.id}.${setting.name}`).toContain(value);
      }
    }
  });
});

it.each(cases.same)("%s is read as %s", (theirs, ours) => {
  expect(writeParts(readParts(theirs))).toBe(ours);
  expect(readParts(ours)).toEqual(readParts(theirs));
});

describe("a value joined from several (plan 92)", () => {
  it.each(cases.joined.map((one) => [one.expression, one]))("%j", (expression, { texts, values }) => {
    const parts = { texts, values: values.map(({ source, changes }) => ({ source, changes: changes.map(([id, settings]) => change(id, settings)) })) };
    expect(writeParts(parts)).toBe(expression);
    expect(readParts(expression)).toEqual(parts);
  });
  it("one value has the texts around it as a change of its own", () => {
    expect(readParts("No. {{ json.v }}")).toEqual({ texts: ["", ""], values: [{ source: V, changes: [change("wrap", { before: "No. ", after: "" })] }] });
    expect(writeParts(readParts("No. {{ json.v }}"))).toBe("No. {{ json.v }}");
    expect(readParts("")).toEqual({ texts: ["", ""], values: [{ source: { from: "text", text: "" }, changes: [] }] });
  });
  it("one that is more than the window can show makes all of it so, and so do too many", () => {
    expect(readParts("{{ json.a }} {{ json.b | tojson }}")).toBeNull();
    expect(readParts("{{ json.a }}{{ json.b == 1 }}")).toBeNull();
    expect(readParts("{{ json.a }}".repeat(20)).values).toHaveLength(20);
    expect(readParts("{{ json.a }}".repeat(21))).toBeNull();
  });
});

it("changes one after another", () => {
  const build = { source: { from: "step", step: "Get", reader: "origin", path: ["a b"] }, changes: [change("split", { by: "/", take: "first" }), change("case", { how: "lower" }), change("text"), change("wrap", { before: "x ", after: "" })] };
  expect(writeBuild(build)).toBe('x {{ origin["Get"]["a b"] | split("/") | first | lower | text }}');
  expect(readBuild(writeBuild(build))).toEqual(build);
  const middle = { source: V, changes: [change("wrap", { before: "a", after: "b" }), change("case", { how: "upper" })] };
  expect(writeBuild(middle)).toBe('{{ json.v | wrap("a", "b") | upper }}');
  expect(readBuild(writeBuild(middle))).toEqual(middle);
  // a text with texts around it is a text: it was read back as one, and written otherwise
  const own = { source: { from: "text", text: "a" }, changes: [change("wrap", { before: "{", after: "}" })] };
  expect(writeBuild(own)).toBe("{a}");
  expect(writeBuild({ ...own, changes: [change("wrap", { before: "{{", after: "" })] })).toBe('{{ "{\\u007ba" }}');
});

it("a list or an object is made a text before a filter that takes one, nothing too", () => {
  const build = (...changes) => writeBuild({ source: V, changes });
  expect(build(change("item", { take: "first" }), change("trim"))).toBe("{{ json.v | first | text | trim }}");
  expect(build(change("trim"), change("case", { how: "upper" }))).toBe("{{ json.v | text | trim | upper }}");
  expect(build(change("trim"), change("if_empty", { other: { kind: "text", text: "x" } }), change("trim"))).toBe('{{ json.v | text | trim | if_empty("x") | trim }}');
  expect(build(change("if_empty", { other: { kind: "text", text: "x" } }), change("trim"))).toBe('{{ json.v | if_empty("x") | text | trim }}');
  expect(build(change("split", { take: "all" }), change("urlencode"))).toBe('{{ json.v | split(",") | text | urlencode | replace("/", "%2F") }}');
  expect(build(change("pad"), change("cut"), change("trim"))).toBe("{{ json.v | pad(4) | cut(0, 4) | trim }}");
  // the time and a number are no text either: Encode gave 2026-12-28%2016%3A58, Shorten found no length
  expect(writeBuild({ source: { from: "now" }, changes: [change("urlencode")] })).toBe('{{ now | text | urlencode | replace("/", "%2F") }}');
  expect(build(change("count"), change("shorten"))).toBe('{{ json.v | length | text | truncate(100, true, "…", 0) }}');
  expect(build(change("cut"), change("trim"))).toBe("{{ json.v | cut(0, 4) | text | trim }}");
  const said = { source: V, changes: [change("trim"), change("text"), change("trim")] }; // one asked for stays
  expect(readBuild(writeBuild(said))).toEqual(said);
  expect(build(change("if_empty", { other: { kind: "field", source: V } }), change("trim"))).toBe("{{ json.v | if_empty(json.v) | text | trim }}");
  expect(writeBuild({ source: { from: "text", text: "a" }, changes: [change("case", { how: "upper" })] })).toBe('{{ "a" | upper }}');
});

it.each(["{{ json.a | nofilter }}", "{{ json.a | tojson }}", "{{ json.a | round(2) }}", "{{ json.a | split(json.b) }}", "{{ json.a | sort(attribute=json.b) }}", "{{ json.a | cut(3, 1) }}", "{{ json.a | cut(0) }}", "{{ json.a | rounded(-2) }}",
  "{{ json.a | map('upper') | list }}", "{{ json.a | map(attribute='id') | list }}", "{{ json.a | sort }}", "{{ json.a | unique | list }}", "{{ json.a | truncate(9) }}", "{{ json.a | at(1.5) }}", "{{ json.a | plus('x') }}", "{{ json.a | text(none) }}",
  '{{ json.a | map("text", nothing="?") | join(", ") }}', '{{ json.a | map("text", none) | join(", ") }}', "{{ json.a == 1 }}"])("more than the window can show: %s", (text) => {
  expect(readBuild(text)).toBeNull();
});

it("a filter given more than the change gives it is no part of it", () => {
  const ids = (text) => readBuild(text).changes.map((one) => one.id);
  expect(ids('{{ json.n | rounded(2, way="up") | decimals(2) }}')).toEqual(["rounded", "decimals"]);
  expect(ids("{{ json.n | rounded(places=2) | decimals(2) }}")).toEqual(["decimals"]);
  expect(ids("{{ json.n | rounded(3) | decimals(2) }}")).toEqual(["rounded", "decimals"]);
  expect(readBuild('{{ json.n | urlencode | replace("/", "%2F", 1) }}')).toBeNull();
  expect(readBuild('{{ json.n | decimals(2) | replace(".", ",", 1) }}')).toBeNull();
});

it("a number typed with more digits than a number here holds goes in as it is written", () => {
  const typed = (text) => writeBuild({ source: V, changes: [change("reckon", { other: { kind: "number", text } })] });
  expect(typed("123456789012345678")).toBe("{{ json.v | times(123456789012345678) }}");
  expect(typed(" 1,21 ")).toBe("{{ json.v | times(1.21) }}");
  expect(typed(",5")).toBe("{{ json.v | times(0.5) }}");
  expect(typed("+3")).toBe("{{ json.v | times(3) }}");
  expect(typed("-,5")).toBe("{{ json.v | times(-0.5) }}");
  expect(typed("-000123456789012345678")).toBe("{{ json.v | times(-123456789012345678) }}"); // no expression begins a number with a zero
  expect(typed("0,10")).toBe("{{ json.v | times(0.1) }}");
  expect(readBuild(typed("123456789012345678")).changes[0].settings.other).toEqual({ kind: "number", text: "123456789012345678" });
});

it("says what is wrong with a setting, only of those that are shown", () => {
  expect(problemsOf(change("split", { by: "" }))).toEqual({ by: "Enter what to split the text by." });
  expect(problemsOf(change("split", { take: "nth", place: "x" }))).toEqual({ place: "Enter a whole number other than 0." });
  expect(problemsOf(change("split", { take: "nth", place: "0" }))).toEqual({ place: "Enter a whole number other than 0." });
  expect(problemsOf(change("split", { take: "last", place: "x" }))).toEqual({});
  expect(problemsOf(change("cut", { how: "range", start: "5", end: "4" }))).toEqual({ end: "The end is before the start." });
  expect(problemsOf(change("reckon", { other: { kind: "number", text: "a" } }))).toEqual({ other: "This is no number." });
  expect(problemsOf(change("reckon", { other: { kind: "number", text: "1,250" } }))).toEqual({ other: "A comma before three digits is unclear: write 1250 or 1.25." }); // as the server has it
  expect(problemsOf(change("reckon", { other: { kind: "number", text: "0,125" } }))).toEqual({});
  expect(problemsOf(change("reckon", { other: { kind: "field", source: { from: "input", path: [] } } }))).toEqual({ other: "Choose a field." });
  expect(problemsOf(change("pad", { sign: "ab" }))).toEqual({ sign: "Pad with a single character." });
  expect(problemsOf(change("pad", { sign: "😀" }))).toEqual({});
  for (const one of OPERATIONS) expect(shownSettings(emptyOf(one.id)).every((some) => some.label && some.name)).toBe(true);
});

it("the group that fits the value comes first", () => {
  const names = (kind) => groupsFor(kind).map(([id]) => id);
  expect(names("list")).toEqual(["list", "text", "number", "other"]);
  expect(names("text")).toEqual(["text", "number", "list", "other"]);
  expect(names("object")[0]).toBe("other");
  expect(names(null)).toEqual(GROUPS.map(([id]) => id));
  for (const one of OPERATIONS) expect(GROUPS.map(([id]) => id)).toContain(one.group);
  expect(operation("nothing")).toBeUndefined();
});
