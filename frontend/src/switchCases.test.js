// SPDX-License-Identifier: AGPL-3.0-or-later
// Switch's cases (plans 53 and 66): its outputs are its rows by their ids and Other; a case taken away takes its
// connections along, in one change that Undo takes back.
import { describe, expect, test } from "vitest";
import { addNode, caseLabels, connect, createGraph, LABEL_MOST, outputsOf, replace, setParams, shortLabel, undo } from "./graph.js";
import { changedPins } from "./run/pinning.js";

const rows = (...ids) => ids.map((id) => ({ id, value: "" }));
const TYPES = {
  manualTrigger: { type: "manualTrigger", label: "Manual trigger", inputs: [], outputs: ["main"], params: [] },
  noOp: { type: "noOp", label: "No operation", inputs: ["main"], outputs: ["main"], params: [] },
  switch: { type: "switch", label: "Switch", type_version: 3, inputs: ["main"], outputs: ["other"], counted_outputs: "cases",
    params: [{ name: "value", default: "" }, { name: "cases", kind: "rows", default: rows("1", "2") }] },
};

describe("Switch's cases", () => {
  test("its outputs are its cases by their ids, each once, and Other; a step without cases has all of its own", () => {
    expect(outputsOf({ params: {} }, TYPES.switch)).toEqual(["1", "2", "other"]);
    expect(outputsOf({ params: { cases: [...rows("7", "2", "7"), null, { id: "0" }] } }, TYPES.switch)).toEqual(["7", "2", "other"]);
    expect(outputsOf({ params: {} }, TYPES.noOp)).toEqual(["main"]);
  });

  test("a case it does not have takes no connection; one taken away takes its own along, Undo brings it back", () => {
    const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
    const sw = addNode(graph, TYPES.switch, { x: 0, y: 0 });
    const next = addNode(graph, TYPES.noOp, { x: 300, y: 0 });
    expect(connect(graph, sw.id, "6", next.id, "main", TYPES)).toBe(false);
    setParams(graph, sw.id, { cases: rows("1", "6") }, TYPES);
    expect(connect(graph, sw.id, "6", next.id, "main", TYPES)).toBe(true);
    expect(connect(graph, sw.id, "other", next.id, "main", TYPES)).toBe(true);
    setParams(graph, sw.id, { cases: rows("1") }, TYPES);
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
      nodes: [{ id: "s", type: "switch", type_version: 3, name: "Switch", params: { cases: rows("2") }, position: [0, 0] },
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

// A case's text names its output on the canvas (the owner, 9. 12.: "1 = auto" shows auto), unless the step says
// its numbers; an empty case keeps its number, a long text is cut and given whole on hover.
describe("the names of Switch's outputs on the canvas", () => {
  const rowsType = { type: "switch", inputs: ["main"], outputs: ["other"], counted_outputs: "cases",
    params: [{ name: "cases", kind: "rows", default: [], columns: [{ name: "value" }] }] };
  const cases = [{ id: "1", value: "auto" }, { id: "2", value: "  " }, { id: "3", value: "{{ json.kind }}" }];

  test("each case by its text, an empty one by its number", () => {
    expect(caseLabels({ params: { cases } }, rowsType)).toEqual({ 1: "auto", 3: "{{ json.kind }}" });
    expect(caseLabels({ params: { cases, labels: "value" } }, rowsType)).toEqual({ 1: "auto", 3: "{{ json.kind }}" });
  });

  test("by its number when the step says so, and none for a step without rows of outputs", () => {
    expect(caseLabels({ params: { cases, labels: "number" } }, rowsType)).toEqual({});
    expect(caseLabels({ params: {} }, TYPES.noOp)).toEqual({});
  });

  test("a long text is cut to LABEL_MOST letters with an ellipsis; a short one is kept", () => {
    expect(shortLabel("auto")).toBe("auto");
    const long = "a very long case text that goes on";
    expect(shortLabel(long)).toBe(`${long.slice(0, LABEL_MOST - 1)}…`);
    expect(shortLabel(long).length).toBe(LABEL_MOST);
  });
});

// Plan 74 (the owner, 9. 12.): Other can be turned off: its output goes, and its connection with it in one Undo.
describe("Switch without Other", () => {
  const rowsType = { type: "switch", inputs: ["main"], outputs: ["other"], counted_outputs: "cases",
    optional_outputs: { other: "other" },
    params: [{ name: "cases", kind: "rows", default: [] }, { name: "other", kind: "switch", default: true }] };
  const TYPES2 = { ...TYPES, switch: rowsType };

  test("its outputs without Other when it is off, with it when on or not set", () => {
    const cases = [{ id: "1", value: "a" }];
    expect(outputsOf({ params: { cases, other: false } }, rowsType)).toEqual(["1"]);
    expect(outputsOf({ params: { cases, other: true } }, rowsType)).toEqual(["1", "other"]);
    expect(outputsOf({ params: { cases } }, rowsType)).toEqual(["1", "other"]);
  });

  test("turned off, its connection goes with it; Undo brings both back", () => {  // Review Focus 4
    const graph = createGraph({ engine_version: 1, settings: {}, edges: [], nodes: [
      { id: "s", type: "switch", name: "S", position: [0, 0], params: { cases: [{ id: "1", value: "a" }] } },
      { id: "n", type: "noOp", name: "N", position: [300, 0], params: {} }] });
    connect(graph, "s", "other", "n", "main", TYPES2);
    expect(graph.definition.edges.length).toBe(1);
    setParams(graph, "s", { other: false }, TYPES2);
    expect(graph.definition.edges).toEqual([]);
    undo(graph);
    expect(graph.definition.edges.map((one) => one.output)).toEqual(["other"]);
    expect(graph.definition.nodes[0].params.other).toBeUndefined();
  });
});

// Plan 76: a case of another condition than equals is named by its condition and value; is empty by its condition.
describe("the names of Switch's outputs with conditions", () => {
  const rowsType = { type: "switch", inputs: ["main"], outputs: ["other"], counted_outputs: "cases",
    params: [{ name: "cases", kind: "rows", default: [], columns: [
      { name: "operator", kind: "choice", choices: [{ value: "equals", label: "rovná se" },
        { value: "not_contains", label: "neobsahuje" }, { value: "is_empty", label: "je prázdné" }] },
      { name: "value", kind: "text" }] }] };

  test("equals by its value, another by its condition and value, is empty by its condition", () => {
    const cases = [{ id: "1", operator: "equals", value: "auto" }, { id: "2", operator: "not_contains", value: "x" },
      { id: "3", operator: "is_empty", value: "" }, { id: "4", operator: "not_contains", value: "" }];
    expect(caseLabels({ params: { cases } }, rowsType)).toEqual({ 1: "auto", 2: "neobsahuje x", 3: "je prázdné" });
  });
});
