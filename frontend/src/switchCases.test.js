// SPDX-License-Identifier: AGPL-3.0-or-later
// Switch with its own number of cases (plan 53): its outputs are the cases it uses and Other; fewer cases take away
// the connections of those gone, in one change that Undo takes back.
import { describe, expect, test } from "vitest";
import { addNode, connect, createGraph, outputsOf, replace, setParam, undo } from "./graph.js";
import { changedPins } from "./run/pinning.js";

const CASES = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"];
const TYPES = {
  manualTrigger: { type: "manualTrigger", label: "Manual trigger", inputs: [], outputs: ["main"], params: [] },
  noOp: { type: "noOp", label: "No operation", inputs: ["main"], outputs: ["main"], params: [] },
  switch: { type: "switch", label: "Switch", inputs: ["main"], outputs: [...CASES, "other"], counted_outputs: "cases",
    params: [{ name: "value", default: "" }, { name: "cases", default: "4" }] },
};

describe("Switch's cases (plan 53)", () => {
  test("its outputs are the cases it uses and Other; a step without cases has all of its own", () => {
    expect(outputsOf({ params: {} }, TYPES.switch)).toEqual(["1", "2", "3", "4", "other"]);
    expect(outputsOf({ params: { cases: "6" } }, TYPES.switch)).toEqual(["1", "2", "3", "4", "5", "6", "other"]);
    expect(outputsOf({ params: {} }, TYPES.noOp)).toEqual(["main"]);
  });

  test("a case it does not use takes no connection; fewer cases take theirs away, Undo brings them back", () => {
    const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
    const sw = addNode(graph, TYPES.switch, { x: 0, y: 0 });
    const next = addNode(graph, TYPES.noOp, { x: 300, y: 0 });
    expect(connect(graph, sw.id, "6", next.id, "main", TYPES)).toBe(false);
    setParam(graph, sw.id, "cases", "6", TYPES);
    expect(connect(graph, sw.id, "6", next.id, "main", TYPES)).toBe(true);
    expect(connect(graph, sw.id, "other", next.id, "main", TYPES)).toBe(true);
    setParam(graph, sw.id, "cases", "3", TYPES);
    expect(graph.definition.edges.map((edge) => edge.output)).toEqual(["other"]);
    undo(graph);
    expect(graph.definition.edges.map((edge) => edge.output).sort()).toEqual(["6", "other"]);
  });
});

describe("connections from outputs a step no longer has (review of plans 51-54, M7)", () => {
  test("a merge or a restored version drops them: none would be drawn, nor could be deleted", () => {
    const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
    const content = {
      engine_version: 1, settings: {},
      nodes: [{ id: "s", type: "switch", name: "Switch", params: { cases: "2" }, position: [0, 0] },
        { id: "n", type: "noOp", name: "Next", params: {}, position: [300, 0] }],
      edges: [{ from: "s", output: "2", to: "n", input: "main" }, { from: "s", output: "3", to: "n", input: "main" }],
    };
    replace(graph, content, TYPES);
    expect(graph.definition.edges.map((edge) => edge.output)).toEqual(["2"]);
  });
});

describe("pins renewed after a run (review of plans 51-54, I1)", () => {
  test("the steps whose pinned data changed are named, to be kept on the server again", () => {
    const before = { a: { main: [{ json: { x: 1 }, binary: { f: { id: "old" } } }] }, b: { main: [{ json: {} }] } };
    const after = { a: { main: [{ json: { x: 1 }, binary: { f: { id: "new" } } }] }, b: { main: [{ json: {} }] } };
    expect(changedPins(before, after)).toEqual(["a"]);
  });
});
