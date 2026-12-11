// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 66 (review of plans 64-67): the editor converts a step of version 1 as the server does — what it opens and what
// is pasted from an editor of before; the same cases as tests/test_step_versions.py.
import { expect, test } from "vitest";
import CASES from "./stepVersions.cases.json";
import { upgradeNode } from "./stepVersions.js";
import { createGraph, pasteSteps } from "./graph.js";

test.each(CASES.cases)("%s %j", (type, before, after, version = 1) => {
  const node = { id: "a", type, type_version: version, params: before };
  expect(upgradeNode(node)).toEqual({ id: "a", type, type_version: CASES.latest[type], params: after });
});

test("a step of version 2 or of another type stays as it is", () => {
  const sort = { id: "a", type: "sort", type_version: 2, params: { order: [] } };
  expect(upgradeNode(sort)).toBe(sort);
  const set = { id: "b", type: "set", type_version: 1, params: { fields: [] } };
  expect(upgradeNode(set)).toBe(set);
});

test("a definition opened and steps pasted from an editor of before are converted", () => {
  const graph = createGraph({ engine_version: 1, settings: {}, edges: [], nodes: [
    { id: "s", name: "Sort", type: "sort", type_version: 1, position: [0, 0], params: { field1: "total" } }] });
  expect(graph.definition.nodes[0]).toMatchObject({ type_version: 2, params: { order: [{ field: "total",
    direction: "asc" }] } });
  const copied = JSON.stringify({ flowyard: "steps", origin: "", edges: [], nodes: [
    { id: "w", name: "Kind", type: "switch", type_version: 1, position: [0, 0], params: { value: "x", cases: "2" },
      credentials: {}, settings: {} }] });
  const TYPES = { switch: { type: "switch", outputs: ["other"], params: [] } };
  const [pasted] = pasteSteps(graph, copied, TYPES);
  const node = graph.definition.nodes.find((one) => one.id === pasted);
  expect(node ? [node.type_version, node.params.cases.map((one) => one.id)] : null).toEqual([3, ["1", "2"]]);
});

test("a type named as an object's own property is no step of a version (code review of 1.2.0)", () => {
  for (const type of ["constructor", "toString", "__proto__"]) {
    const node = { id: "a", type, type_version: 1, params: {} };
    expect(upgradeNode(node)).toBe(node);
  }
});
