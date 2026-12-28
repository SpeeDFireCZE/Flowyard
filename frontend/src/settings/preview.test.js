// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { nowOf, previewed, readerFor } from "./preview.js";

test("the shown parameters whose value has an expression, each as it is stored (plan 18, Task 9)", () => {
  const params = [{ name: "url", kind: "text" }, { name: "body", kind: "json" }, { name: "rows", kind: "pairs" },
    { name: "plain", kind: "text" }, { name: "mode", kind: "choice", default: "a" },
    { name: "hidden", kind: "text", shown_when: { mode: ["b"] } }];
  // the body went as one text, in which steps["Fetch"] had \" around the name: a right one was a syntax error
  const body = { a: '{{ steps["Fetch"][0].id }}', b: [1] };
  const values = { url: "https://x/{{ json.id }}", body, rows: [{ name: "a", value: "{{ json.a }}" }], plain: "no expression",
    hidden: "{{ json.x }}" };
  expect(previewed(params, values)).toEqual([["url", "https://x/{{ json.id }}"], ["body", body]]);
  expect(previewed(params, {})).toEqual([]);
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
  // no answer, or nothing it could be tried on: as it is right for most
  for (const [status, body] of [[200, { ran: false, result: null, error: null }], [403, { error: "not_allowed" }], [0, null]]) {
    expect(await readerFor("Fetch", says(status, body))).toBe("origin");
  }
  expect(await readerFor("Fetch", () => Promise.reject(new Error("no network")))).toBe("origin");
});
