// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import * as graphs from "./graph.js";
import * as packs from "./packages.js";
import { copySteps, putIn, readSteps } from "./pasting.js";

const TYPES = {
  manualTrigger: { type: "manualTrigger", group: "trigger", inputs: [], outputs: ["main"], label: "Start", params: [] },
  set: { type: "set", group: "data", inputs: ["main"], outputs: ["main"], label: "Set", params: [] },
  if: { type: "if", group: "logic", inputs: ["main"], outputs: ["true", "false"], label: "IF", params: [] },
  packageInput: { type: "packageInput", group: "logic", inputs: [], outputs: ["main"], label: "Package input", params: [] },
  packageOutput: { type: "packageOutput", group: "logic", inputs: ["main"], outputs: [], label: "Package output",
    params: [] },
  runPackage: { type: "runPackage", group: "logic", inputs: ["main"], outputs: ["main"], label: "Run package",
    params: [{ name: "package", default: "" }] },
};

function step(id, type, x, y = 0) {
  return { id, name: id, type, type_version: 1, position: [x, y], params: {}, credentials: {}, settings: {} };
}

function edge(from, to, output = "main", input = "main") {
  return { from, output, to, input };
}

// Start → A → B → C
function line() {
  return graphs.createGraph({ nodes: [step("m", "manualTrigger", 0), step("a", "set", 200), step("b", "set", 400),
    step("c", "set", 600)], edges: [edge("m", "a"), edge("a", "b"), edge("b", "c")] });
}

describe("packages of steps in the editor (plan 38)", () => {
  test("pack keeps the flow: the selection's way in and out go to a Run package", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    expect(made.refused).toBeUndefined();
    const definition = graph.definition;
    const run = graphs.findNode(graph, made.runId);
    expect(run.type).toBe("runPackage");
    expect(run.params.package).toBe(made.packageId);
    const [input, output] = packs.ends(graph, made.packageId);
    const pairs = definition.edges.map((one) => `${one.from}>${one.to}`).sort();
    expect(pairs).toEqual([`${input}>a`, `${made.runId}>c`, `b>${output}`, "a>b", `m>${made.runId}`].sort());
    expect(packs.members(graph, made.packageId).sort()).toEqual(["a", "b", input, output].sort());
    expect(definition.packages).toEqual([{ id: made.packageId, name: "Package", folded: false }]);
    packs.pack(graph, ["c"], TYPES, "Balíček");
    expect(graph.definition.packages[1].name).toBe("Balíček");
  });

  test("pack refuses two ways in or out, a start, and steps of a package", () => {
    const ONE_WAY = "Packing takes steps with one way in and one way out.";
    const graph = graphs.createGraph({ nodes: [step("m", "manualTrigger", 0), step("i", "if", 200),
      step("a", "set", 400), step("b", "set", 400, 200), step("c", "set", 600)],
    edges: [edge("m", "i"), edge("i", "a", "true"), edge("i", "b", "false"), edge("a", "c"), edge("b", "c")] });
    expect(packs.pack(graph, ["a", "b"], TYPES)).toEqual({ refused: ONE_WAY });
    expect(packs.pack(graph, ["m", "i"], TYPES)).toEqual({ refused: "A start cannot go into a package." });
    expect(packs.pack(graph, [], TYPES)).toEqual({ refused: "Choose the steps to pack first." });
    const two = line();
    two.definition.edges.push(edge("a", "c"));
    expect(packs.pack(two, ["a", "b"], TYPES)).toEqual({ refused: ONE_WAY });
    const packed = line();
    const made = packs.pack(packed, ["a"], TYPES);
    expect(packs.pack(packed, ["a", made.runId], TYPES)).toEqual({ refused: "These steps are in a package already." });
  });

  test("unpack with one caller puts the steps back in its place", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    expect(packs.unpack(graph, made.packageId)).toEqual({ done: true, callers: 1 });
    const definition = graph.definition;
    expect(definition.edges.map((one) => `${one.from}>${one.to}`).sort()).toEqual(["a>b", "b>c", "m>a"]);
    expect(definition.nodes.map((one) => one.id).sort()).toEqual(["a", "b", "c", "m"]);
    expect(definition.nodes.some((one) => one.package)).toBe(false);
    expect(definition.packages).toBeUndefined();
  });

  test("unpack asks before it drops callers when there are several", () => {
    const graph = line();
    const made = packs.pack(graph, ["b"], TYPES);
    const again = graphs.addNode(graph, TYPES.runPackage, { x: 0, y: 600 });
    graphs.setParams(graph, again.id, { package: made.packageId });
    expect(packs.unpack(graph, made.packageId)).toEqual({ done: false, callers: 2 });
    expect(packs.unpack(graph, made.packageId, { drop: true })).toEqual({ done: true, callers: 2 });
    expect(graph.definition.nodes.some((one) => one.type === "runPackage")).toBe(false);
  });

  test("fold, a name of its own, and a new empty package with its ends", () => {
    const graph = line();
    const made = packs.pack(graph, ["a"], TYPES);
    packs.fold(graph, made.packageId, true);
    expect(graph.definition.packages[0].folded).toBe(true);
    const other = packs.newPackage(graph, { x: 0, y: 800 }, TYPES);
    expect(packs.renamePackage(graph, other, "package")).toBe(packs.NAME_TAKEN);
    expect(packs.renamePackage(graph, other, "")).toBe(packs.BAD_NAME);
    expect(packs.renamePackage(graph, other, "Check customer")).toBe(null);
    expect(packs.members(graph, other).length).toBe(2);
  });

  test("a step joins and leaves a package only while it is not connected; the ends never leave", () => {
    const graph = line();
    const made = packs.pack(graph, ["a"], TYPES);
    const loose = graphs.addNode(graph, TYPES.set, { x: 900, y: 900 });
    expect(packs.joinPackage(graph, loose.id, made.packageId, TYPES)).toBe(true);
    expect(packs.joinPackage(graph, loose.id, null, TYPES)).toBe(true);
    expect(packs.joinPackage(graph, "c", made.packageId, TYPES)).toBe(false);  // connected outside
    const [input] = packs.ends(graph, made.packageId);
    expect(packs.joinPackage(graph, input, null, TYPES)).toBe(false);
    const call = graphs.addNode(graph, TYPES.runPackage, { x: 900, y: 1200 });  // no package holds one: no save took it
    expect(packs.joinPackage(graph, call.id, made.packageId, TYPES)).toBe(false);
  });

  test("the frame holds its steps; folded it is a block", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const box = packs.frameOf(graph, made.packageId);
    for (const id of packs.members(graph, made.packageId)) {
      const [x, y] = graphs.findNode(graph, id).position;
      expect(x >= box.x && y >= box.y && x <= box.x + box.width && y <= box.y + box.height).toBe(true);
    }
    packs.fold(graph, made.packageId, true);
    expect(packs.frameOf(graph, made.packageId).height).toBeLessThan(box.height);
  });

  test("a frame, folded or not, is never narrower than its head as drawn (the owner, 7. 12.: the name did not fit)", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    expect(packs.frameOf(graph, made.packageId, null, () => 1500).width).toBe(1500);
    const head = () => 760;  // a long name, its count and its buttons, as the canvas measured them
    packs.fold(graph, made.packageId, true);
    expect(packs.frameOf(graph, made.packageId, null, head).width).toBe(760);
    expect(packs.frameOf(graph, made.packageId).width).toBeLessThan(760);
  });

  test("the frame holds its steps as they are drawn: a wide or tall one too", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const ids = packs.members(graph, made.packageId);
    const wide = { width: 320, height: 96 };  // a long name, as the canvas measured it
    const sizeOf = (id) => (id === ids[ids.length - 1] ? wide : null);
    const box = packs.frameOf(graph, made.packageId, sizeOf);
    for (const id of ids) {
      const [x, y] = graphs.findNode(graph, id).position;
      const size = sizeOf(id) || { width: 220, height: 72 };
      expect(x + size.width).toBeLessThanOrEqual(box.x + box.width - 16);
      expect(y + size.height).toBeLessThanOrEqual(box.y + box.height - 16);
    }
    expect(packs.frameOf(graph, made.packageId).width).toBeLessThan(box.width);  // unmeasured: about a step
  });

  test("a step added from a step of a package, or put in its frame, belongs to it (the owner, 7. 12.)", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const [, inner] = packs.members(graph, made.packageId).filter((id) => id === "a" || id === "b");
    expect(packs.packageFor(graph, { x: 5000, y: 5000 }, { node: inner, side: "source" }, TYPES.set))
      .toBe(made.packageId);
    const box = packs.frameOf(graph, made.packageId);
    expect(packs.packageFor(graph, { x: box.x + 40, y: box.y + box.height - 10 }, null, TYPES.set)).toBe(made.packageId);
    expect(packs.packageFor(graph, { x: -5000, y: -5000 }, null, TYPES.set)).toBe(null);
    expect(packs.packageFor(graph, { x: -5000, y: -5000 }, { node: "c", side: "source" }, TYPES.set)).toBe(null);
    // a start, a Run package or a package's end never goes into one
    expect(packs.packageFor(graph, { x: 0, y: 0 }, { node: inner, side: "source" }, TYPES.manualTrigger)).toBe(null);
    expect(packs.packageFor(graph, { x: 0, y: 0 }, { node: inner, side: "source" }, TYPES.runPackage)).toBe(null);
    // put in the frame as the canvas draws it: a wide step makes it wider (review of 7. 12.)
    const wide = () => ({ width: 600, height: 72 });
    const drawn = packs.frameOf(graph, made.packageId, wide);
    const far = { x: drawn.x + drawn.width - 5, y: drawn.y + drawn.height - 10 };
    expect(packs.packageFor(graph, far, null, TYPES.set)).toBe(null);
    expect(packs.packageFor(graph, far, null, TYPES.set, wide)).toBe(made.packageId);
  });

  test("folding a package moves the packages under it up, unfolding moves them down (the owner, 7. 12.)", () => {
    const step = (id, x, y, packageId, type = "set") => ({ id, type, name: id, position: [x, y], params: {},
      credentials: {}, settings: {}, package: packageId });
    const graph = graphs.createGraph({ nodes: [step("ai", 0, 200, "A", "packageInput"), step("a1", 0, 500, "A"),
      step("ao", 260, 500, "A", "packageOutput"), step("bi", 0, 800, "B", "packageInput"),
      step("bo", 260, 800, "B", "packageOutput"), step("ci", 2000, 800, "C", "packageInput"),
      step("co", 2260, 800, "C", "packageOutput")], edges: [],
    packages: [{ id: "A", name: "A" }, { id: "B", name: "B" }, { id: "C", name: "C" }] });
    const open = packs.frameOf(graph, "A");
    const under = packs.frameOf(graph, "B");
    const gap = under.y - (open.y + open.height);
    packs.fold(graph, "A", true);
    const shut = packs.frameOf(graph, "A");
    expect(packs.frameOf(graph, "B").y - (shut.y + shut.height)).toBe(gap);  // the same gap: moved up
    expect(packs.frameOf(graph, "C").y).toBe(packs.frameOf(graph, "C").y);  // C is beside, not under: stays
    expect(graphs.findNode(graph, "ci").position).toEqual([2000, 800]);
    packs.fold(graph, "A", false);
    expect(packs.frameOf(graph, "B").y).toBe(under.y);  // back down
    graphs.undo(graph);  // one Undo: folded again, B up again
    expect(packs.frameOf(graph, "B").y - (shut.y + shut.height)).toBe(gap);
  });

  test("a package deleted whole: its steps, its ends, its frame and what runs it, one Undo (the owner, 7. 12.)", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const before = graph.definition.nodes.length;
    packs.deletePackage(graph, made.packageId);
    expect(graph.definition.nodes.map((node) => node.id).sort()).toEqual(["c", "m"]);
    expect(graph.definition.edges).toEqual([]);  // the connections to what runs it went with it
    expect(graph.definition.packages).toBeUndefined();
    graphs.undo(graph);
    expect(graph.definition.nodes.length).toBe(before);
  });

  test("a package is chosen whole when all its steps are (the owner, 7. 12.)", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const inside = packs.members(graph, made.packageId);
    expect(packs.wholeIn(graph, [...inside, "c"])).toEqual([made.packageId]);
    expect(packs.wholeIn(graph, ["a", "c"])).toEqual([]);
  });

  test("removing the chosen steps takes a package chosen whole with it, and keeps the ends of one chosen in part", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const inside = packs.members(graph, made.packageId);
    const before = graph.definition.nodes.length;
    expect(packs.removeChosen(graph, { nodes: [...inside, "c"] })).toBe(true);  // its 4, c and its caller
    expect(graph.definition.nodes.map((node) => node.id)).toEqual(["m"]);
    expect(graph.definition.packages).toBeUndefined();
    graphs.undo(graph);
    expect(graph.definition.nodes.length).toBe(before);
    const ends = inside.filter((id) => !["a", "b"].includes(id));
    expect(packs.removeChosen(graph, { nodes: [...ends, "a"] })).toBe(true);
    expect(graph.definition.nodes.length).toBe(before - 1);
    expect(graph.definition.nodes.map((node) => node.id)).toEqual(expect.arrayContaining(ends));
    expect(packs.removeChosen(graph, { nodes: ends })).toBe(false);
  });

  test("folding moves the loose steps under the frame too, by the frame as drawn (review of plan 61, M11)", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const tall = (id) => (id === "a" ? { width: 220, height: 300 } : null);  // a step measured taller than the default
    const drawn = packs.frameOf(graph, made.packageId, tall);
    const bottom = drawn.y + drawn.height + 200;
    graph.definition.nodes.push(step("below", "set", drawn.x + 20, bottom),
      step("aside", "set", drawn.x + drawn.width + 400, bottom));
    packs.fold(graph, made.packageId, true, tall);
    const shrunk = drawn.height - packs.frameOf(graph, made.packageId, tall).height;
    expect(shrunk).toBeGreaterThan(250);  // by the frame as drawn, the tall step in it
    expect(graphs.findNode(graph, "below").position[1]).toBe(bottom - shrunk);
    expect(graphs.findNode(graph, "aside").position[1]).toBe(bottom);  // not under it
  });

  test("removing the chosen takes the chosen connections too (review of plan 61, M8)", () => {
    const graph = line();
    packs.pack(graph, ["a", "b"], TYPES);
    const edge = graph.definition.edges.find((one) => one.from === "m");  // m to the package's call, not to c
    packs.removeChosen(graph, { nodes: ["c"], edges: [graphs.edgeKey(edge)] });
    expect(graph.definition.edges.some((one) => one.from === "m")).toBe(false);
    expect(graph.definition.nodes.some((one) => one.id === "c")).toBe(false);
  });

  test("the ends are never deleted alone", () => {
    const graph = line();
    const made = packs.pack(graph, ["a"], TYPES);
    const [input, output] = packs.ends(graph, made.packageId);
    graphs.remove(graph, { nodes: [input, output, "a"] });
    expect(packs.ends(graph, made.packageId)).toEqual([input, output]);
    expect(graphs.findNode(graph, "a")).toBeUndefined();
  });
});

describe("copy and paste out of a package (plan 38)", () => {
  test("a pasted step joins no package and no connection points at an end that was not pasted", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const [input] = packs.ends(graph, made.packageId);
    const { ids: added, left } = putIn(graph, readSteps(copySteps(graph, [input, "a", "b"], "here"), TYPES), TYPES);
    expect([added.length, left]).toEqual([2, 0]);  // the way from the package's input is nothing lost
    const ids = new Set(graph.definition.nodes.map((one) => one.id));
    expect(graph.definition.edges.every((one) => ids.has(one.from) && ids.has(one.to))).toBe(true);
    expect(added.every((id) => !graphs.findNode(graph, id).package)).toBe(true);
  });
});

describe("a step dropped on the canvas (plan 38)", () => {
  test("packageAt finds the unfolded frame a point is in, never the step's own box alone", () => {
    const graph = line();
    const made = packs.pack(graph, ["a", "b"], TYPES);
    const box = packs.frameOf(graph, made.packageId);
    const inside = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    expect(packs.packageAt(graph.definition, inside)).toBe(made.packageId);
    expect(packs.packageAt(graph.definition, { x: box.x - 50, y: box.y - 50 })).toBe(null);
    // as the canvas draws it (part D's review of 7. 12.): a wide step and a long head make the frame larger than
    // the steps' usual size; a point there is in the package
    const wide = () => ({ width: 600, height: 72 });
    const drawn = packs.frameOf(graph, made.packageId, wide, () => 900);
    const far = { x: drawn.x + drawn.width - 5, y: drawn.y + 10 };
    expect(packs.packageAt(graph.definition, far)).toBe(null);  // the usual size: outside
    expect(packs.packageAt(graph.definition, far, wide, () => 900)).toBe(made.packageId);
    packs.fold(graph, made.packageId, true);
    expect(packs.packageAt(graph.definition, inside)).toBe(null);
  });

});

describe("the review of plan 38", () => {
  test("Pack refuses a Loop or an Approval, which a package cannot hold", () => {
    const types = { ...TYPES, loop: { type: "loop", group: "logic", inputs: ["main", "back"], outputs: ["batch", "done"],
      label: "Loop", params: [] } };
    const graph = graphs.createGraph({ nodes: [step("m", "manualTrigger", 0), step("l", "loop", 200)],
      edges: [edge("m", "l")] });
    expect(packs.pack(graph, ["l"], types).refused).toMatch("A Loop, an Approval");
  });

  test("Pack says which steps outside read a packed one: they get nothing from it; a packed one reads those before", () => {
    const graph = line();
    graphs.findNode(graph, "c").params = { fields: [{ name: "x", value: "{{ steps['a'][0].x }}" }] };
    graphs.findNode(graph, "b").params = { fields: [{ name: "x", value: '{{ steps["m"][0].x ~ steps["a"][0].x }}' }] };
    const made = packs.pack(graph, ["a", "b"], TYPES);
    expect(made.refused).toBeUndefined();
    expect(made.across).toEqual(["c"]);
  });

  test("a step dropped into a frame joins it in the move's own step of undo", () => {
    const graph = line();
    const made = packs.pack(graph, ["a"], TYPES);
    const loose = graphs.addNode(graph, TYPES.set, { x: 900, y: 900 });
    const before = graph.past.length;
    graphs.moveAll(graph, { [loose.id]: [950, 950] });
    expect(packs.joinPackage(graph, loose.id, made.packageId, TYPES)).toBe(true);
    expect(graph.past.length).toBe(before + 1);
  });
});

describe("Unpack leaves the flow as it ran (audit of 24. 12. 2026, area A12)", () => {
  const ways = (graph) => Object.fromEntries(graph.definition.edges.map((one) => [`${one.from}>${one.to}`, !one.disabled]));
  const edgeOf = (graph, from, to) => graph.definition.edges.find((one) => one.from === from && one.to === to);

  test("a connection off before or in the package stays off; a package's step runs no more than its call did", () => {
    const inPackage = line();
    const made = packs.pack(inPackage, ["a", "b"], TYPES);
    edgeOf(inPackage, packs.ends(inPackage, made.packageId)[0], "a").disabled = true;
    packs.unpack(inPackage, made.packageId);
    expect(ways(inPackage)).toEqual({ "m>a": false, "a>b": true, "b>c": true });

    const outside = line();
    const other = packs.pack(outside, ["a", "b"], TYPES);
    edgeOf(outside, other.runId, "c").disabled = true;
    packs.unpack(outside, other.packageId);
    expect(ways(outside)).toEqual({ "m>a": true, "a>b": true, "b>c": false });

    const off = line();
    const third = packs.pack(off, ["a", "b"], TYPES);
    graphs.switchSteps(off, [third.runId]);
    packs.unpack(off, third.packageId);
    expect(off.definition.nodes.map((node) => [node.id, node.settings.disabled === true]))
      .toEqual([["m", false], ["a", true], ["b", true], ["c", false]]);
  });

  test("a way straight through a package leads through, and the call's output Error leads nowhere of its own", () => {
    const graph = line();
    const made = packs.pack(graph, ["a"], TYPES);
    const [input, output] = packs.ends(graph, made.packageId);
    graph.definition.edges = graph.definition.edges.filter((one) => ![one.from, one.to].includes("a"));
    graph.definition.edges.push(edge(input, output), edge(made.runId, "c", "error"));
    packs.unpack(graph, made.packageId);
    expect(ways(graph)).toEqual({ "m>b": true, "b>c": true });
  });

  test("a full workflow packs nothing more and takes no empty package", () => {
    const nodes = Array.from({ length: 498 }, (_, n) => step(`s${n}`, "set", n * 300));
    const graph = graphs.createGraph({ nodes, edges: [] });
    expect(packs.pack(graph, ["s1"], TYPES)).toEqual({ refused: graphs.TOO_MANY });
    expect(packs.newPackage(graph, { x: 0, y: 900 }, TYPES)).toBeTruthy();
    expect(packs.newPackage(graph, { x: 0, y: 1800 }, TYPES)).toBe(null);
    expect(graph.past.length).toBe(1);
  });
});
