// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 66 (review of plans 64-67): the editor converts a step of version 1 as the server does — what it opens and what
// is pasted from an editor of before; the same cases as tests/test_step_versions.py.
import { expect, test } from "vitest";
import CASES from "./stepVersions.cases.json";
import { upgradeNode } from "./stepVersions.js";
import { createGraph } from "./graph.js";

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

test("a step that came without parameters has none", () => {
  const bare = { id: "h", name: "Call", type: "httpRequest", position: [0, 0] };
  expect([upgradeNode(bare), upgradeNode({ ...bare, params: null })]).toEqual([{ ...bare, params: {} }, { ...bare, params: {} }]);
  expect(createGraph({ nodes: [bare], edges: [] }).definition.nodes[0].params).toEqual({});
});

test("a definition opened from an editor of before is converted", () => {
  const graph = createGraph({ engine_version: 1, settings: {}, edges: [], nodes: [
    { id: "s", name: "Sort", type: "sort", type_version: 1, position: [0, 0], params: { field1: "total" } }] });
  expect(graph.definition.nodes[0]).toMatchObject({ type_version: 2, params: { order: [{ field: "total",
    direction: "asc" }] } });
});

test("a type named as an object's own property is no step of a version (code review of 1.2.0)", () => {
  for (const type of ["constructor", "toString", "__proto__"]) {
    const node = { id: "a", type, type_version: 1, params: {} };
    expect(upgradeNode(node)).toBe(node);
  }
});
