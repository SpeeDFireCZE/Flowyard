// SPDX-License-Identifier: AGPL-3.0-or-later
// Tidy up (plan 16, Task 6): the flow laid out left to right in layers, branches under each other,
// loose steps in a row under it, at the old top left corner; one Undo restores it (Review Focus 4).
import { describe, expect, it } from "vitest";
import { createGraph, findNode, PORT_GAP, STEP_SIZE, stepHeight, undo } from "./graph.js";
import { frameOf } from "./packages.js";
import { COLUMN, ROW, tidy } from "./tidy.js";

function flow(nodes, edges) {
  return createGraph({ nodes: nodes.map(([id, x, y]) => ({ id, type: "set", name: id, position: [x, y], params: {} })),
    edges: edges.map(([from, to, output = "main", disabled = false]) => ({ from, output, to, input: "main",
      ...(disabled ? { disabled: true } : {}) })) });
}

const at = (graph) => Object.fromEntries(graph.definition.nodes.map((node) => [node.id, node.position]));

function overlaps(graph) {
  const nodes = graph.definition.nodes;
  return nodes.some((a, i) => nodes.slice(i + 1).some((b) =>
    Math.abs(a.position[0] - b.position[0]) < COLUMN && Math.abs(a.position[1] - b.position[1]) < ROW));
}

describe("tidy up", () => {
  it("leaves the way back of a loop out: the loop before its batch, a line again (plan 20)", () => {
    const graph = createGraph({ nodes: [["l", "loop", 600, 0], ["a", "set", 0, 0], ["d", "set", 300, 300]]
      .map(([id, type, x, y]) => ({ id, type, name: id, position: [x, y], params: {} })),
    edges: [{ from: "l", output: "batch", to: "a", input: "main" }, { from: "a", output: "main", to: "l", input: "back" },
      { from: "l", output: "done", to: "d", input: "main" }] });
    expect(tidy(graph)).toBe(true);
    const placed = at(graph);
    expect(placed.l[0] < placed.a[0] && placed.l[0] < placed.d[0]).toBe(true);
  });

  it("lays a line out left to right at the old top left corner", () => {
    const graph = flow([["a", 40, 300], ["b", 900, 20], ["c", 300, 600]], [["a", "b"], ["b", "c"]]);
    expect(tidy(graph)).toBe(true);
    expect(at(graph)).toEqual({ a: [40, 20], b: [40 + COLUMN, 20], c: [40 + 2 * COLUMN, 20] });
  });

  it("leaves a wide step its room, in the flow and among the loose ones (audit of 24. 12. 2026)", () => {
    const graph = flow([["a", 0, 0], ["b", 300, 0], ["c", 600, 0], ["l1", 0, 600], ["l2", 300, 600]], [["a", "b"], ["b", "c"]]);
    const widths = { a: 446, l1: 351.4 };  // names of 60 letters, as the canvas measured them
    const sizeOf = (id) => (id in widths ? { width: widths[id], height: 72 } : null);
    expect(tidy(graph, null, sizeOf)).toBe(true);
    expect(at(graph)).toEqual({ a: [0, 0], b: [506, 0], c: [786, 0], l1: [0, 110], l2: [412, 110] });
    expect(tidy(graph, null, sizeOf)).toBe(false);
  });

  it("puts the branches of an IF under each other, centred on their step", () => {
    const graph = flow([["i", 0, 0], ["t", 500, 500], ["f", 500, -500]], [["i", "t", "true"], ["i", "f", "false"]]);
    tidy(graph);
    const p = at(graph);
    expect([p.t[0], p.f[0]]).toEqual([COLUMN, COLUMN]);
    expect(p.f[1] < p.t[1]).toBe(true); // the one higher before stays higher
    expect(p.i[1]).toBe((p.t[1] + p.f[1]) / 2);
    expect(overlaps(graph)).toBe(false);
  });

  it("lays a diamond out in three layers and two triggers in the first", () => {
    const graph = flow([["s1", 0, 0], ["s2", 0, 300], ["a", 0, 600], ["b", 0, 900], ["d", 0, 1200]],
      [["s1", "a"], ["s2", "b"], ["a", "d"], ["b", "d"]]);
    tidy(graph);
    const p = at(graph);
    expect([p.s1[0], p.s2[0], p.a[0], p.b[0], p.d[0]]).toEqual([0, 0, COLUMN, COLUMN, 2 * COLUMN]);
    expect(overlaps(graph)).toBe(false);
  });

  it("counts a turned-off connection and puts loose steps in a row under the flow", () => {
    const graph = flow([["a", 0, 0], ["b", 0, 100], ["loose1", 50, 50], ["loose2", 10, 10]], [["a", "b", "main", true]]);
    tidy(graph);
    const p = at(graph);
    expect(p.b[0]).toBe(p.a[0] + COLUMN);
    expect(p.loose1[1]).toBeGreaterThan(p.a[1]);
    expect(p.loose2[1]).toBe(p.loose1[1]);
    expect(overlaps(graph)).toBe(false);
  });

  it("is the same every time, moves nothing the second time, and one Undo restores it", () => {
    const make = () => flow([["a", 13, 7], ["b", 400, 900], ["c", 220, -40], ["d", 5, 5]],
      [["a", "b"], ["a", "c"], ["c", "d"]]);
    const first = make();
    const second = make();
    tidy(first);
    tidy(second);
    expect(at(first)).toEqual(at(second));
    expect(tidy(first)).toBe(false);
    undo(first);
    expect(at(first)).toEqual(at(make()));
  });

  it("does nothing to an empty flow", () => {
    expect(tidy(flow([], []))).toBe(false);
  });

  // Start → Run A → Run B → End, and two packages: A (in → a1 → a2 → out) and B (in → b1 → out), drawn in a heap
  // over the flow (the owner, 7. 12.: Tidy up moved a package into the middle, over the steps).
  function packed() {
    const step = (id, x, y, packageId, type = "set") => ({ id, type, name: id, position: [x, y], params: {},
      ...(packageId ? { package: packageId } : {}) });
    const edge = (from, to) => ({ from, output: "main", to, input: "main" });
    return createGraph({
      nodes: [step("m", 0, 0), step("ra", 300, 0, null, "runPackage"), step("rb", 600, 0, null, "runPackage"),
        step("e", 900, 0), step("ai", 200, 40, "A", "packageInput"), step("a1", 500, 40, "A"), step("a2", 100, 20, "A"),
        step("ao", 700, 60, "A", "packageOutput"), step("bi", 250, 10, "B", "packageInput"), step("b1", 300, 30, "B"),
        step("bo", 350, 50, "B", "packageOutput")],
      edges: [edge("m", "ra"), edge("ra", "rb"), edge("rb", "e"), edge("ai", "a1"), edge("a1", "a2"), edge("a2", "ao"),
        edge("bi", "b1"), edge("b1", "bo")],
      packages: [{ id: "A", name: "A" }, { id: "B", name: "B" }] });
  }

  it("puts the packages under the flow, one under another (the owner, 7. 12.)", () => {
    const graph = packed();
    expect(tidy(graph)).toBe(true);
    const placed = at(graph);
    const frames = ["A", "B"].map((id) => frameOf(graph, id));
    const flowBottom = Math.max(...["m", "ra", "rb", "e"].map((id) => placed[id][1])) + ROW;
    for (const frame of frames) expect(frame.y).toBeGreaterThanOrEqual(flowBottom);  // under the flow, never over it
    expect(frames[0].x).toBe(frames[1].x);  // one column, from the flow's left
    expect(frames[0].x).toBe(placed.m[0] - 32);
    expect(frames[1].y).toBeGreaterThan(frames[0].y + frames[0].height);  // under each other, apart
    expect(frames[1].y - (frames[0].y + frames[0].height)).toBeLessThanOrEqual(60);  // never far apart
    // each package laid out as a flow of its own
    expect(placed.ai[0] < placed.a1[0] && placed.a1[0] < placed.a2[0] && placed.a2[0] < placed.ao[0]).toBe(true);
    expect(overlaps(graph)).toBe(false);
  });

  it("lays the flow out as without packages, and a second Tidy up moves nothing", () => {
    const graph = packed();
    tidy(graph);
    const placed = at(graph);
    expect([placed.m[1], placed.ra[1], placed.rb[1], placed.e[1]]).toEqual([0, 0, 0, 0]);
    expect(tidy(graph)).toBe(false);
  });

  it("a workflow of packages only stays where it is after a second Tidy up", () => {
    const graph = packed();
    graph.definition.nodes = graph.definition.nodes.filter((node) => node.package);
    graph.definition.edges = graph.definition.edges.filter((edge) => !["m", "ra", "rb", "e"].includes(edge.from));
    tidy(graph);
    expect(tidy(graph)).toBe(false);
  });

  it("a folded package takes the room of its folded frame only", () => {
    const graph = packed();
    graph.definition.packages[0].folded = true;
    tidy(graph);
    const [a, b] = ["A", "B"].map((id) => frameOf(graph, id));
    expect(b.y - (a.y + a.height)).toBeLessThanOrEqual(60);
  });

  it("puts a branching step's children in the order of its outputs (the owner, 7. 12.)", () => {
    const types = { if: { type: "if", outputs: ["true", "false"] }, set: { type: "set", outputs: ["main"] },
      switch: { type: "switch", outputs: ["0", "1", "2", "3"] } };
    const graph = createGraph({ nodes: [["i", "if", 0, 0], ["no", "set", 300, -200], ["yes", "set", 300, 200]]
      .map(([id, type, x, y]) => ({ id, type, name: id, position: [x, y], params: {} })),
    edges: [{ from: "i", output: "true", to: "yes", input: "main" }, { from: "i", output: "false", to: "no", input: "main" }] });
    tidy(graph, types);
    expect(at(graph).yes[1]).toBeLessThan(at(graph).no[1]);  // true above false, whatever stood where before
    const cases = createGraph({ nodes: [["s", "switch", 0, 0], ["c", "set", 300, -300], ["b", "set", 300, 0], ["a", "set", 300, 300]]
      .map(([id, type, x, y]) => ({ id, type, name: id, position: [x, y], params: {} })),
    edges: [["0", "a"], ["1", "b"], ["2", "c"]].map(([output, to]) => ({ from: "s", output, to, input: "main" })) });
    tidy(cases, types);
    const placed = at(cases);
    expect(placed.a[1] < placed.b[1] && placed.b[1] < placed.c[1]).toBe(true);
    expect(tidy(cases, types)).toBe(false);  // a second Tidy up moves nothing
  });
});

// A step grows with its inputs or outputs (the owner, 9. 12.: a Switch of ten cases had them on top of each other), and
// Tidy up gives a tall step the room it takes, so it never covers a step above or below it.
describe("a step as tall as its outputs", () => {
  const switchType = { type: "switch", inputs: ["main"], outputs: ["other"], counted_outputs: "cases",
    params: [{ name: "cases", kind: "rows", default: [] }] };
  const types = { switch: switchType, set: { type: "set", inputs: ["main"], outputs: ["main"] } };
  const tenCases = { cases: Array.from({ length: 10 }, (_, index) => ({ id: String(index + 1), value: `v${index}` })) };
  const step = ([id, type, x, y]) => ({ id, type, name: id, position: [x, y],
    params: type === "switch" ? tenCases : {} });

  it("is the usual height up to two, then PORT_GAP between each of them", () => {
    expect(stepHeight({ params: {} }, types.set)).toBe(STEP_SIZE.height);
    expect(stepHeight({ params: { cases: [{ id: "1" }] } }, switchType)).toBe(STEP_SIZE.height);  // 1 and other
    expect(stepHeight({ params: tenCases }, switchType)).toBe(PORT_GAP * 12);  // ten cases and other: 11 outputs
    expect(stepHeight({ params: {} }, { inputs: ["a", "b", "c", "d"], outputs: ["main"] })).toBe(PORT_GAP * 5);
  });

  it("is given its room by Tidy up: the steps beside it in its layer stay clear of it", () => {
    const graph = createGraph({ nodes: [["t", "set", 0, 0], ["s", "switch", 300, 0], ["n", "set", 300, 100],
      ["m", "set", 300, -100]].map(step),
    edges: [["t", "s"], ["t", "n"], ["t", "m"]].map(([from, to]) => ({ from, output: "main", to, input: "main" })) });
    tidy(graph, types);
    const placed = at(graph);
    const tall = stepHeight(findNode(graph, "s"), switchType);
    const heightOf = (id) => (id === "s" ? tall : STEP_SIZE.height);
    const boxes = ["m", "s", "n"].map((id) => [placed[id][1], placed[id][1] + heightOf(id)])
      .sort((a, b) => a[0] - b[0]);
    for (let index = 1; index < boxes.length; index += 1) {
      expect(boxes[index][0] - boxes[index - 1][1]).toBeGreaterThanOrEqual(ROW - STEP_SIZE.height);
    }
    const middle = (id) => placed[id][1] + heightOf(id) / 2;  // the layer still centred on its parent
    const middles = ["m", "s", "n"].map(middle).sort((a, b) => a - b);
    expect(middle("t")).toBe((middles[0] + middles[2]) / 2);
    expect(tidy(graph, types)).toBe(false);  // a second Tidy up moves nothing
  });

  it("puts loose steps under the bottom of a tall step, not under its top", () => {
    const graph = createGraph({ nodes: [["t", "set", 0, 0], ["s", "switch", 300, 0], ["loose", "set", 0, 900]]
      .map(step),
    edges: [{ from: "t", output: "main", to: "s", input: "main" }] });
    tidy(graph, types);
    const placed = at(graph);
    expect(placed.loose[1]).toBeGreaterThanOrEqual(placed.s[1] + PORT_GAP * 12 + ROW - STEP_SIZE.height);
  });
});
