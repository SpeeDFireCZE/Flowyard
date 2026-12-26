// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { dropText, keepText, unkept, unkeptOf } from "./unkept.js";

const node = (id, params) => ({ id, params });

test("a text that is no value is kept by its step and field until it is mended", () => {
  const call = node("a", { body: { total: 1 } });
  keepText(call, "body", '{"total": 1,}', "no json");
  expect(unkept(node("a", { body: { total: 1 } }), "body").text).toBe('{"total": 1,}'); // the window opened again
  expect(unkept(node("b", { body: { total: 1 } }), "body")).toBe(null);
  expect(unkept(call, "headers")).toBe(null);
  expect(unkeptOf([call, node("b", { body: { total: 1 } })])).toEqual([{ node_id: "a", field: "body", message: "no json" }]);
  dropText(call, "body");
  expect([unkept(call, "body"), unkeptOf([call])]).toEqual([null, []]);
});

test("a text in a field that a choice hides stops nothing until it is shown again", () => {
  const types = { answer: { params: [{ name: "body", kind: "choice", default: "json" }, { name: "json", shown_when: { body: ["json"] } }] } };
  const answer = (body) => ({ id: "a", type: "answer", params: { ...(body && { body }) } });
  keepText(answer(), "json", "{,}", "no json");
  expect([undefined, "json", "text"].map((body) => unkeptOf([answer(body)], types).length)).toEqual([1, 1, 0]);
  dropText(answer(), "json");
});

test("a value changed since then (Undo, a version put back) or a step taken away has no such text", () => {
  const call = node("a", {}); // nothing stored yet: a field at its default
  keepText(call, "body", "{", "no json");
  expect(unkeptOf([call]).length).toBe(1);
  expect(unkeptOf([node("a", { body: null })]).length).toBe(1);
  expect(unkeptOf([node("a", { body: { back: true } })])).toEqual([]);
  expect(unkeptOf([])).toEqual([]);
  dropText(call, "body");
});
