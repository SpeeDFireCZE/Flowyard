// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it, test } from "vitest";
import { conditionIn, conditionsIn, countOf, isOlder, nowOf, questions, readerFor, switchIn } from "./preview.js";

const namesOf = (type, values) => questions(type, values).map((one) => one.name);

test("the shown parameters whose value has an expression, each as it is stored (plan 18, Task 9)", () => {
  const params = [{ name: "url", kind: "text" }, { name: "body", kind: "json" }, { name: "rows", kind: "pairs" },
    { name: "plain", kind: "text" }, { name: "mode", kind: "choice", default: "a" },
    { name: "hidden", kind: "text", shown_when: { mode: ["b"] } }];
  // the body went as one text, in which steps["Fetch"] had \" around the name: a right one was a syntax error
  const body = { a: '{{ steps["Fetch"][0].id }}', b: [1] };
  const values = { url: "https://x/{{ json.id }}", body, rows: [{ name: "a", value: "a" }], plain: "no expression", hidden: "{{ json.x }}" };
  const asked = questions({ params }, values);
  expect(asked.map((one) => [one.name, one.body])).toEqual([["url", { value: "https://x/{{ json.id }}" }], ["body", { value: body }]]);
  expect(asked[0].read({ result: "https://x/5", error: null })).toEqual({ url: { text: "https://x/5" } });
  expect(asked[0].read({ result: null, error: "no" })).toEqual({ url: { error: "no" } });
  expect(asked[0].read({ result: "https://x/5\u200b\n", error: null })).toEqual({ url: { text: "https://x/5‹U+200B›↵" } }); // as the data beside it
  expect(questions({ params }, {})).toEqual([]);
});

test("the workflow now: what leads into the step, by its inputs, and the steps' names", () => {
  const lead = (from, input, more = {}) => ({ from, output: "main", to: "x", input, ...more });
  const edges = [lead("b1", "b"), lead("a1", "a"), lead("off", "a", { disabled: true }), lead("loop", "back"),
    lead("a2", "a", { output: "error" }), { from: "a1", output: "main", to: "y", input: "main" }];
  expect(nowOf({ id: "x" }, ["a", "b", "back"], edges, [{ id: "a1", name: "Order" }]))
    .toEqual({ into: [["a1", "main"], ["a2", "error"], ["b1", "main"]], names: { a1: "Order" } });
});

test("a field of an earlier step is read from the item this one was made of, unless the run shows that nobody can tell which", async () => {
  const asked = [];
  const says = (status, body) => (value) => { asked.push(value); return Promise.resolve({ status, body }); };
  expect(await readerFor('Fetch "all"', says(200, { ran: true, result: "true", error: null }))).toBe("origin");
  expect(asked).toEqual(['{{ origin["Fetch \\"all\\""] is defined }}']);
  expect(await readerFor("Fetch", says(200, { ran: true, result: null, error: "This item does not come from one item of “Fetch” alone…" }))).toBe("steps");
  // in a loop, or of a long run, its records do not say which item it was; the run knows
  expect(await readerFor("Fetch", says(200, { ran: true, result: null, error: "This cannot be shown here…", untold: true }))).toBe("origin");
  // no answer, or nothing it could be tried on: as it is right for most
  for (const [status, body] of [[200, { ran: false, result: null, error: null }], [403, { error: "not_allowed" }], [0, null]]) {
    expect(await readerFor("Fetch", says(status, body))).toBe("origin");
  }
  expect(await readerFor("Fetch", () => Promise.reject(new Error("no network")))).toBe("origin");
});

describe("the rows of a name and a value (plan 91)", () => {
  const params = [{ name: "fields", kind: "pairs" }, { name: "query", kind: "pairs", shown_when: { mode: ["get"] } }, { name: "url", kind: "text" }, { name: "names", kind: "pairs", plain_values: true }];
  const rows = [{ name: "a", value: "{{ json.a }}" }, { name: "b", value: "plain" }, { name: "c", value: 5 }, { name: "d", value: "{{ json.d }}" }];
  it("those with an expression, each with its place, and older than a row changed since", () => {
    const [asked] = questions({ params }, { fields: rows, query: rows, mode: "post", names: rows });
    expect([asked.name, asked.body]).toEqual(["fields", { values: ["{{ json.a }}", "{{ json.d }}"] }]);
    const { rows: said } = asked.read({ results: [{ result: "", error: null }, { result: null, error: "no" }] }).fields;
    expect([Object.keys(said), said[0].text, said[3].error]).toEqual([["0", "3"], "empty", "no"]);
    expect([isOlder(said[0], rows[0].value), isOlder(said[0], rows[3].value)]).toEqual([false, true]);
    expect(said[0].of).toBe("{{ json.a }}"); // of its value alone: a row renamed since is the same
    expect(namesOf({ params }, { fields: [], mode: "get", query: rows })).toEqual(["query"]);
    expect(namesOf({ params }, {})).toEqual([]);
  });
  it("no more than one call takes", () => {
    const many = (length) => Array.from({ length: 100 }, (_one, index) => ({ name: String(index), value: `{{ json.a }}${"x".repeat(length)}` }));
    expect(questions({ params }, { fields: many(500) })[0].body.values).toHaveLength(60);
    expect(questions({ params }, { fields: many(9000) })[0].body.values).toHaveLength(4);
  });
});

describe("conditions (plans 92 to 94)", () => {
  const type = { params: [{ name: "conditions", kind: "conditions" }, { name: "combine", kind: "choice", default: "all", joins: "conditions" }] };
  const rows = [{ left: "{{ json.a }}", operator: "greater", right: "5" }, { left: "5", operator: "equals", right: "5", group: 2 }];
  const counted = { of: 10, all: 10, met: 7, failed: 0 };
  it("a new one", () => {
    expect(conditionIn()).toEqual({ left: "", operator: "equals", right: "" });
  });
  it("all of them are asked about, for they hold together or not", () => {
    const [asked] = questions(type, { conditions: rows });
    expect(asked.body).toEqual({ values: [], conditions: [{ ...rows[0], group: 1 }, rows[1]], combine: "all" });
    expect(questions(type, { conditions: rows, combine: "any" })[0].body.combine).toBe("any");
    expect(questions(type, { conditions: [{ left: "{{ json.a }}" }] })[0].body.conditions).toEqual([{ left: "{{ json.a }}", operator: "equals", right: "", group: 1 }]);
    expect(questions(type, { conditions: [] })).toEqual([]);
    const { rows: said, together } = asked.read({ conditions: [{ operator: "greater", holds: true, met: 7, failed: 0 }, { operator: "equals", holds: true, met: 10, failed: 0 }], together: { holds: true, groups: { 1: true, 2: true } }, counted }).conditions;
    expect([said[0].count, said[1].count, together.count]).toEqual([{ items: "Met by 7 of 10 items", failed: "" }, { items: "Met by 10 of 10 items", failed: "" }, { items: "Met by 7 of 10 items", failed: "" }]);
    expect([isOlder(said[0], conditionIn(rows[0])), isOlder(said[0], conditionIn({ ...rows[0], operator: "less" })), isOlder(said[0], conditionIn({ ...rows[0], group: 2 }))]).toEqual([false, true, false]);
    expect([together.holds, together.groups]).toEqual([true, { 1: true, 2: true }]);
    expect([isOlder(together, conditionsIn(rows, "all")), isOlder(together, conditionsIn(rows, "any")), isOlder(together, conditionsIn(rows.slice(1), "all"))]).toEqual([false, true, true]);
  });
  it("what the records do not tell of a condition is not said, of the others it is", () => {
    const [asked] = questions(type, { conditions: rows });
    const { rows: said, together } = asked.read({ conditions: [{ holds: true, met: null, failed: null }, { holds: true, met: 3, failed: 1 }], together: { holds: true, groups: {} }, counted: { of: 10, all: 10, met: null, failed: null } }).conditions;
    expect([said[0].count, said[1].count, together.count]).toEqual([null, { items: "Met by 3 of 10 items", failed: "cannot be worked out: 1" }, null]);
  });
  it("groups numbered with a gap, or not in their order, are asked about as the window shows them", () => {
    const [asked] = questions(type, { conditions: [{ ...rows[1], group: 7 }, { ...rows[0], group: 3 }] });
    expect(asked.body.conditions).toEqual([{ ...rows[0], group: 1 }, { ...rows[1], group: 2 }]);
  });
  it("of more than one call takes nothing is said together", () => {
    const [asked] = questions(type, { conditions: Array.from({ length: 70 }, () => rows[0]) });
    expect(asked.body.conditions).toHaveLength(60);
    expect(asked.read({ conditions: asked.body.conditions.map(() => ({ holds: true, met: 1, failed: 0 })), together: { holds: true, groups: {} }, counted }).conditions.together).toBeNull();
  });
});

describe("a number (plan 96)", () => {
  const type = { type: "wait", params: [{ name: "seconds", kind: "number", expression: true }, { name: "note", kind: "text" }] };
  it("the server is asked for a number, so a text that is none is said", () => {
    const [seconds, note] = questions(type, { seconds: "{{ json.n }}", note: "{{ json.n }}" });
    expect(seconds.body).toEqual({ value: "{{ json.n }}", number: { type: "wait", name: "seconds" } });
    expect(note.body).toEqual({ value: "{{ json.n }}" });
    expect(seconds.read({ error: null, result: "30" })).toEqual({ seconds: { text: "30" } });
  });
  it("with its unit where it has one", () => {
    const period = { type: "approval", params: [{ name: "valid_for", kind: "number", expression: true, unit: { param: "valid_unit", of: { hours: 1, days: 24 } } },
      { name: "valid_unit", kind: "choice", default: "hours" }] };
    expect(questions(period, { valid_for: "{{ json.n }}", valid_unit: "days" })[0].body.number).toEqual({ type: "approval", name: "valid_for", unit: "days" });
    expect(questions(period, { valid_for: "{{ json.n }}" })[0].body.number.unit).toBe("hours");
  });
  it("one that is written there is not asked about", () => expect(questions(type, { seconds: 5 })).toEqual([]));
});

describe("Switch: how many items go where (plan 93)", () => {
  const type = { counted_outputs: "cases", params: [{ name: "value", kind: "text" }, { name: "cases", kind: "rows" }, { name: "other", kind: "switch", default: true }] };
  const values = { value: "{{ json.a }}", cases: [{ id: "1", operator: "equals", value: "x" }, { id: "4", operator: "is_empty", value: "" }] };
  it("each case, and Other", () => {
    const asked = questions(type, values).find((one) => one.name === "cases");
    expect(asked.body).toEqual({ values: [], switch: { ...values, other: true } });
    const said = asked.read({ routes: { 1: 3, other: 5 }, counted: { of: 10, all: 10, met: null, failed: 2 } });
    expect([said.cases.rows[0].text, said.cases.rows[1].text]).toEqual(["3 of 10 items", "0 of 10 items"]);
    expect(said.other.count).toEqual({ items: "5 of 10 items", failed: "cannot be worked out: 2" });
    expect([isOlder(said.other, switchIn(type, values)), isOlder(said.other, switchIn(type, { ...values, other: false }))]).toEqual([false, true]);
    expect([isOlder(said.cases, switchIn(type, values)), isOlder(said.cases, switchIn(type, { ...values, other: false }))]).toEqual([false, true]);
    expect(asked.read({ routes: {}, counted: null })).toEqual({}); // a single item
    expect(asked.quiet).toBe(true);
  });
  it("a single item: where it goes, for nothing else says it", () => {
    const one = { of: 1, all: 1, met: null, failed: 0 };
    const read = (other, answer) => questions(type, { ...values, other }).find((some) => some.name === "cases").read(answer);
    const here = read(true, { routes: { 4: 1 }, counted: one });
    expect([here.cases.rows, here.other]).toEqual([[null, { text: "The item goes here." }], undefined]);
    expect(read(true, { routes: { other: 1 }, counted: one }).other.count).toEqual({ items: "The item goes here.", failed: "" });
    const nowhere = read(false, { routes: {}, counted: one });
    expect([nowhere.cases.rows, nowhere.other.count]).toEqual([[null, null], { items: "The item goes nowhere: it fits no case.", failed: "" }]);
    expect(read(true, { routes: {}, counted: { ...one, failed: 1 } }).other.count).toEqual({ items: "", failed: "The item cannot be worked out: a run fails at it." });
  });
  it("with Other off, how many go nowhere", () => {
    const asked = questions(type, { ...values, other: false }).find((one) => one.name === "cases");
    expect(asked.read({ routes: { 1: 3 }, counted: { of: 10, all: 10, met: null, failed: 0 } }).other.count).toEqual({ items: "Go nowhere: 7 of 10 items", failed: "" });
  });
  it("nothing without an expression", () => {
    expect(questions(type, { ...values, value: "x" })).toEqual([]);
  });
});

test("so many items, of the first ones where not all were looked at; those nobody can tell of are said apart", () => {
  expect(countOf({ of: 10, all: 10 }, 7, 0)).toEqual({ items: "Met by 7 of 10 items", failed: "" });
  expect(countOf({ of: 4000, all: 25_000 }, 7, 1)).toEqual({ items: "Met by 7 of the first 4,000 items", failed: "cannot be worked out: 1" });
  expect([countOf(null, null, null), countOf({ of: 10, all: 10 }, null, null)]).toEqual([null, null]);
});
