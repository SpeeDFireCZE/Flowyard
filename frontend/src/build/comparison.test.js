// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { conditionOf, isUnary, readRight, rightProblem, writeRight } from "./comparison.js";

const field = (...path) => ({ kind: "field", source: { from: "input", path } });

it.each([
  ["", { kind: "text", text: "" }],
  ["100", { kind: "text", text: "100" }],
  ["{{ json.limit }}", field("limit")],
  ['{{ json["my limit"][0] }}', field("my limit", 0)],
  ["{{ vars.limit }}", { kind: "field", source: { from: "variable", path: ["limit"] } }],
  ['{{ origin["Get"].id }}', { kind: "field", source: { from: "step", step: "Get", reader: "origin", path: ["id"] } }],
  ["{{ now }}", { kind: "field", source: { from: "now" } }],
  ['{{ "{\\u007b" }}', { kind: "text", text: "{{" }], // a pattern may hold braces
  // more than a field: an expression, typed by hand
  ["{{ json.a | upper }}", { kind: "expression", text: "{{ json.a | upper }}" }],
  ["{{ json.a }} pcs", { kind: "expression", text: "{{ json.a }} pcs" }],
  ["{{ json.a }}{{ json.b }}", { kind: "expression", text: "{{ json.a }}{{ json.b }}" }],
  ["{{ json }}", { kind: "expression", text: "{{ json }}" }],
  ["{{ 5 }}", { kind: "expression", text: "{{ 5 }}" }],
  ["{{ json.a == 1 }}", { kind: "expression", text: "{{ json.a == 1 }}" }],
])("the right side %j is read and written back", (text, right) => {
  expect(readRight(text)).toEqual(right);
  expect(writeRight(right)).toBe(text);
});

it("a number kept as one, or nothing, is its text", () => {
  expect(readRight(5)).toEqual({ kind: "text", text: "5" });
  expect(readRight(undefined)).toEqual({ kind: "text", text: "" });
});

it("a field that was not chosen is said", () => {
  expect(rightProblem("equals", { kind: "field", source: { from: "input", path: [] } })).toBe("Choose a field.");
  expect(rightProblem("equals", field("a"))).toBe("");
  expect(rightProblem("equals", { kind: "text", text: "" })).toBe("");
  expect(rightProblem("is_empty", { kind: "field", source: { from: "input", path: [] } })).toBe(""); // nobody sees it
});

it("a condition as its row keeps it: is empty needs nothing beside it, and nothing hidden is left there", () => {
  expect(["is_empty", "is_not_empty", "equals"].map(isUnary)).toEqual([true, true, false]);
  expect(conditionOf("{{ json.a }}", "equals", 5)).toEqual({ left: "{{ json.a }}", operator: "equals", right: 5 });
  expect(conditionOf("{{ json.a }}", "is_empty", "{{ json.gone | plus(1) }}")).toEqual({ left: "{{ json.a }}", operator: "is_empty", right: "" });
});
