// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 66: rows instead of fixed boxes — added, removed and moved; Switch's cases keep their ids (their outputs).
import { expect, test } from "vitest";
import { moveRow, removeRow } from "./fields.js";
import { addRowOf, canAdd } from "./rows.js";
import { outputsOf } from "../graph.js";

const ORDER = { name: "order", kind: "rows", max: 3, columns: [{ name: "field", kind: "text", default: "" },
  { name: "direction", kind: "choice", choices: [{ value: "asc" }, { value: "desc" }], default: "asc" }] };
const CASES = { name: "cases", kind: "rows", max: 25, ids: true, columns: [{ name: "value", kind: "text", default: "" }] };
const SWITCH = { type: "switch", outputs: ["other"], counted_outputs: "cases",
  params: [{ ...CASES, default: [{ id: "1", value: "" }, { id: "2", value: "" }] }] };

test("a row of each column's default; no more than its max", () => {
  expect(addRowOf(ORDER, [])).toEqual([{ field: "", direction: "asc" }]);
  const full = [{ field: "a", direction: "asc" }, { field: "b", direction: "asc" }, { field: "c", direction: "asc" }];
  expect(canAdd(ORDER, full)).toBe(false);
  expect(addRowOf(ORDER, full)).toBe(full);
});

test("a choice starts with its first one where the step names no default: the server writes that as nothing", () => {
  const cases = { ...CASES, columns: [{ name: "operator", kind: "choice", choices: [{ value: "equals" }, { value: "contains" }], default: "" }, ...CASES.columns] };
  expect(addRowOf(cases, [])).toEqual([{ id: "1", operator: "equals", value: "" }]); // it stood blank, and a run was refused
  const listed = { ...ORDER, columns: [{ name: "kind", kind: "choice", choices: [{ value: "" }, { value: "a" }], default: "" }] };
  expect(addRowOf(listed, [])).toEqual([{ kind: "" }]);
});

test("a case gets the next free number as its id; ids stay when rows move or go", () => {
  const cases = [{ id: "1", value: "a" }, { id: "2", value: "b" }, { id: "3", value: "c" }];
  const less = removeRow(cases, 1);
  expect(less.map((one) => one.id)).toEqual(["1", "3"]);
  expect(addRowOf(CASES, less).map((one) => one.id)).toEqual(["1", "3", "4"]);
  expect(moveRow(cases, 2, -1).map((one) => one.id)).toEqual(["1", "3", "2"]);
  expect(moveRow(cases, 0, -1)).toBe(cases);  // the first stays first
});

test("Switch's outputs are its cases' ids and Other; without rows its default", () => {  // RF 1
  expect(outputsOf({ params: { cases: [{ id: "1", value: "" }, { id: "3", value: "" }] } }, SWITCH))
    .toEqual(["1", "3", "other"]);
  expect(outputsOf({ params: {} }, SWITCH)).toEqual(["1", "2", "other"]);
});

test("a case removed takes only its own connections (review focus 1)", async () => {
  const { addNode, connect, createGraph, setParams } = await import("../graph.js");
  const TYPES = { switch: { ...SWITCH, inputs: ["main"], label: "Switch" },
    noOp: { type: "noOp", label: "No operation", inputs: ["main"], outputs: ["main"], params: [] } };
  const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
  const sw = addNode(graph, TYPES.switch, { x: 0, y: 0 });
  const next = addNode(graph, TYPES.noOp, { x: 300, y: 0 });
  const three = [{ id: "1", value: "a" }, { id: "2", value: "b" }, { id: "3", value: "c" }];
  setParams(graph, sw.id, { cases: three }, TYPES);
  connect(graph, sw.id, "3", next.id, "main", TYPES);
  setParams(graph, sw.id, { cases: removeRow(three, 0) }, TYPES);
  expect(graph.definition.edges.map((one) => one.output)).toEqual(["3"]);
  setParams(graph, sw.id, { cases: removeRow(removeRow(three, 0), 1) }, TYPES);
  expect(graph.definition.edges).toEqual([]);
});

test("only the ids a definition may hold are outputs, as on the server", () => {
  expect(outputsOf({ params: { cases: [{ id: "0" }, { id: "²" }, { id: "7" }] } }, SWITCH)).toEqual(["7", "other"]);
});
