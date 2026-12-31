// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's graph (design of the editor, E2): adding, moving, connecting and removing steps,
// unique names, undo and redo, and whether something changed since the last save.
import { afterEach, describe, expect, test, vi } from "vitest";
import { LIMITS, addNode, connect, neighbours, now, openDraft, rename, createGraph, edgeKey, findNode, isDirty,
  markSaved, newId, moveAll, redo, remove, replace, savedDefinition, savedIs, setCredential, setSetting, switchEdge,
  reached, switchSteps, takeOffCredentials, undo, uniqueName, whyNot } from "./graph.js";

const TYPES = {
  manualTrigger: { type: "manualTrigger", label: "Manual trigger", inputs: [], outputs: ["main"], params: [] },
  httpRequest: { type: "httpRequest", label: "HTTP Request", inputs: ["main"], outputs: ["main"],
    params: [{ name: "method", default: "GET" }, { name: "query", default: [] }] },
  if: { type: "if", label: "IF", inputs: ["main"], outputs: ["true", "false"], params: [] },
};
const EMPTY = { engine_version: 1, nodes: [], edges: [], settings: {} };

describe("graph", () => {
  test("a new step begins with what is best now, one that is there keeps what a missing value has always meant", () => {
    const type = { type: "fromFile", label: "Extract from file", params: [{ name: "trim", default: false, initial: true }, { name: "header", default: true }] };
    expect(addNode(createGraph(EMPTY), type, { x: 0, y: 0 }).params).toEqual({ trim: true, header: true });
  });
  test("a step gets its defaults, a unique name and a whole position", () => {
    const graph = createGraph(EMPTY);
    const first = addNode(graph, TYPES.httpRequest, { x: 10.6, y: 20.2 });
    const second = addNode(graph, TYPES.httpRequest, { x: 300, y: 20 });
    expect(first.name).toBe("HTTP Request");
    expect(second.name).toBe("HTTP Request 2");
    expect(first.position).toEqual([11, 20]);
    expect(first.params).toEqual({ method: "GET", query: [] });
    expect(first.params.query).not.toBe(TYPES.httpRequest.params[1].default);
    expect(first.id).not.toBe(second.id);
  });

  test("a step added from a connection let go on the canvas comes connected, in one undo (the owner, 30. 11.)", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const branch = addNode(graph, TYPES.if, { x: 200, y: 0 });
    const from = (link) => ({ link, types: TYPES });
    const after = addNode(graph, TYPES.httpRequest, { x: 400, y: 0 }, from({ node: branch.id, handle: "false", side: "source" }));
    expect(graph.definition.edges).toEqual([{ from: branch.id, output: "false", to: after.id, input: "main" }]);
    const before = addNode(graph, TYPES.if, { x: 400, y: 200 }, from({ node: after.id, handle: "main", side: "target" }));
    expect(graph.definition.edges[1]).toEqual({ from: before.id, output: "true", to: after.id, input: "main" });
    undo(graph);
    expect(graph.definition.nodes.map((node) => node.id)).toEqual([start.id, branch.id, after.id]);
    expect(graph.definition.edges).toHaveLength(1);
    const trigger = addNode(graph, TYPES.manualTrigger, { x: 0, y: 300 }, from({ node: after.id, handle: "main", side: "source" }));
    expect(findNode(graph, trigger.id)).toBeTruthy(); // a trigger takes no input: added, not connected
    expect(graph.definition.edges).toHaveLength(1);
  });

  test("connections go from an output to an input, once", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const call = addNode(graph, TYPES.httpRequest, { x: 200, y: 0 });
    const branch = addNode(graph, TYPES.if, { x: 400, y: 0 });
    expect(connect(graph, start.id, "main", call.id, "main", TYPES)).toBe(true);
    expect(connect(graph, start.id, "main", call.id, "main", TYPES)).toBe(false);
    expect(connect(graph, call.id, "main", start.id, "main", TYPES)).toBe(false); // into a trigger
    expect(connect(graph, call.id, "main", call.id, "main", TYPES)).toBe(false); // into itself
    expect(connect(graph, branch.id, "maybe", call.id, "main", TYPES)).toBe(false); // no such output
    expect(graph.definition.edges).toEqual([{ from: start.id, output: "main", to: call.id, input: "main" }]);
  });

  test("removing a step removes its connections", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const call = addNode(graph, TYPES.httpRequest, { x: 200, y: 0 });
    connect(graph, start.id, "main", call.id, "main", TYPES);
    remove(graph, { nodes: [call.id], edges: [] });
    expect(graph.definition.nodes.map((node) => node.id)).toEqual([start.id]);
    expect(graph.definition.edges).toEqual([]);
  });

  test("a connection alone can be removed by its key", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const call = addNode(graph, TYPES.httpRequest, { x: 200, y: 0 });
    connect(graph, start.id, "main", call.id, "main", TYPES);
    remove(graph, { nodes: [], edges: [edgeKey(graph.definition.edges[0])] });
    expect(graph.definition.nodes).toHaveLength(2);
    expect(graph.definition.edges).toEqual([]);
  });

  test("undo and redo restore exactly, and a new change forgets the redo", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    moveAll(graph, { [start.id]: [50, 60] });
    const moved = JSON.stringify(graph.definition);
    undo(graph);
    expect(graph.definition.nodes[0].position).toEqual([0, 0]);
    redo(graph);
    expect(JSON.stringify(graph.definition)).toBe(moved);
    undo(graph);
    addNode(graph, TYPES.httpRequest, { x: 1, y: 1 });
    expect(redo(graph)).toBe(false);
  });

  test("a move to the same place is no change", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    markSaved(graph);
    moveAll(graph, { [start.id]: [0.2, -0.3] });
    expect(isDirty(graph)).toBe(false);
  });

  test("dirty after a change, clean after loading and after a save", () => {
    const graph = createGraph(EMPTY);
    expect(isDirty(graph)).toBe(false);
    addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    expect(isDirty(graph)).toBe(true);
    markSaved(graph);
    expect(isDirty(graph)).toBe(false);
    undo(graph);
    expect(isDirty(graph)).toBe(true);
  });
});

describe("a new id", () => {
  afterEach(() => vi.unstubAllGlobals());

  test("is a random UUID, also on a page over plain http, which has no crypto.randomUUID", () => {
    const { crypto } = globalThis;
    vi.stubGlobal("crypto", { getRandomValues: (bytes) => crypto.getRandomValues(bytes) });
    const ids = Array.from({ length: 200 }, newId);
    expect(new Set(ids).size).toBe(200);
    for (const id of ids) expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });
});

describe("a step's name (the owner, 7. 12.)", () => {
  test("is cut to 60 characters when it is renamed", () => {
    const node = { id: "s", name: "Set", type: "set", type_version: 1, position: [0, 0], params: {}, credentials: {},
      settings: {} };
    const graph = createGraph({ engine_version: 1, nodes: [node], edges: [], settings: {} });
    rename(graph, node.id, "x".repeat(90));
    expect(findNode(graph, node.id).name).toBe("x".repeat(60));
  });
});

describe("the steps the connections lead to", () => {
  const way = (from, to) => ({ from, to });
  test("those after a step or before it, itself too, round a circle once", () => {
    const edges = [way("a", "b"), way("b", "c"), way("c", "b"), way("x", "c"), way("d", "e")];
    expect([...reached(["a"], edges)].sort()).toEqual(["a", "b", "c"]);
    expect([...reached(["c"], edges, true)].sort()).toEqual(["a", "b", "c", "x"]);
    expect([...reached(["a", "d"], edges)].sort()).toEqual(["a", "b", "c", "d", "e"]);
    expect(reached([], edges).size).toBe(0);
  });

  test("a long flow is gone through at once, not every connection for every step", () => {
    const steps = 20000;
    const edges = Array.from({ length: steps }, (_one, index) => way(index, index + 1));
    const began = performance.now();
    expect(reached([0], edges).size).toBe(steps + 1);
    expect(performance.now() - began).toBeLessThan(2000); // it took minutes
  });
});

describe("circles (review of plan 09, M6)", () => {
  test("a connection that closes a circle is refused", () => {
    const graph = createGraph(EMPTY);
    const set = { type: "set", label: "Set fields", inputs: ["main"], outputs: ["main"], params: [] };
    const types = { ...TYPES, set };
    const a = addNode(graph, set, { x: 0, y: 0 });
    const b = addNode(graph, set, { x: 200, y: 0 });
    const c = addNode(graph, set, { x: 400, y: 0 });
    expect(connect(graph, a.id, "main", b.id, "main", types)).toBe(true);
    expect(connect(graph, b.id, "main", c.id, "main", types)).toBe(true);
    expect(connect(graph, c.id, "main", a.id, "main", types)).toBe(false);
  });
});

describe("the way back of a loop (plan 20)", () => {
  test("only a connection into a loop's Back from a step of its batch may close a circle", () => {
    const graph = createGraph(EMPTY);
    const set = { type: "set", label: "Set fields", inputs: ["main"], outputs: ["main"], params: [] };
    const loop = { type: "loop", label: "Loop in batches", inputs: ["main", "back"], outputs: ["batch", "done"], params: [] };
    const types = { ...TYPES, set, loop };
    const before = addNode(graph, set, { x: 0, y: 0 });
    const turn = addNode(graph, loop, { x: 200, y: 0 });
    const each = addNode(graph, set, { x: 400, y: 0 });
    const after = addNode(graph, set, { x: 400, y: 200 });
    expect(connect(graph, before.id, "main", turn.id, "main", types)).toBe(true);
    expect(connect(graph, turn.id, "batch", each.id, "main", types)).toBe(true);
    expect(connect(graph, turn.id, "done", after.id, "main", types)).toBe(true);
    expect(connect(graph, each.id, "main", turn.id, "main", types)).toBe(false); // a circle not through Back
    expect(connect(graph, after.id, "main", turn.id, "back", types)).toBe(false); // not from its batch
    expect(connect(graph, each.id, "main", turn.id, "back", types)).toBe(true);
  });

  test("with a way back, steps join inside the batch as anywhere (review of plan 20, I3)", () => {
    const graph = createGraph(EMPTY);
    const set = { type: "set", label: "Set fields", inputs: ["main"], outputs: ["main"], params: [] };
    const loop = { type: "loop", label: "Loop in batches", inputs: ["main", "back"], outputs: ["batch", "done"], params: [] };
    const types = { ...TYPES, set, loop };
    const turn = addNode(graph, loop, { x: 0, y: 0 });
    const call = addNode(graph, set, { x: 400, y: 0 });
    connect(graph, turn.id, "batch", call.id, "main", types);
    connect(graph, call.id, "main", turn.id, "back", types);
    const wait = addNode(graph, set, { x: 200, y: 0 });
    expect(connect(graph, turn.id, "batch", wait.id, "main", types)).toBe(true);
    expect(connect(graph, wait.id, "main", call.id, "main", types)).toBe(true); // Batch → Wait → the call
  });

  test("a way back never skips a loop inside (review of plan 20, I2)", () => {
    const graph = createGraph(EMPTY);
    const set = { type: "set", label: "Set fields", inputs: ["main"], outputs: ["main"], params: [] };
    const loop = { type: "loop", label: "Loop in batches", inputs: ["main", "back"], outputs: ["batch", "done"], params: [] };
    const types = { ...TYPES, set, loop };
    const outer = addNode(graph, loop, { x: 0, y: 0 });
    const inner = addNode(graph, loop, { x: 200, y: 0 });
    const each = addNode(graph, set, { x: 400, y: 0 });
    connect(graph, outer.id, "batch", inner.id, "main", types);
    connect(graph, inner.id, "batch", each.id, "main", types);
    expect(connect(graph, each.id, "main", outer.id, "back", types)).toBe(false);
    expect(connect(graph, each.id, "main", inner.id, "back", types)).toBe(true);
    expect(connect(graph, inner.id, "done", outer.id, "back", types)).toBe(true);
  });
});

describe("a connection turned off (design of the editor, E7)", () => {
  function two() {
    const graph = createGraph(EMPTY);
    const a = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const b = addNode(graph, TYPES.httpRequest, { x: 300, y: 0 });
    connect(graph, a.id, "main", b.id, "main", TYPES);
    markSaved(graph);
    return { graph, a, b, key: edgeKey(graph.definition.edges[0]) };
  }

  test("off, on and back by undo, each a change", () => {
    const { graph, key } = two();
    expect(switchEdge(graph, key)).toBe(true);
    expect(graph.definition.edges[0].disabled).toBe(true);
    expect(isDirty(graph)).toBe(true);
    expect(switchEdge(graph, key)).toBe(true);
    expect("disabled" in graph.definition.edges[0]).toBe(false); // only true is written
    expect(isDirty(graph)).toBe(false);
    undo(graph);
    expect(graph.definition.edges[0].disabled).toBe(true);
  });

  test("an unknown connection changes nothing; drawing it again keeps it off", () => {
    const { graph, a, b, key } = two();
    const steps = graph.past.length;
    expect(switchEdge(graph, "x:main->y:main")).toBe(false);
    expect(graph.past.length).toBe(steps); // no step of undo
    switchEdge(graph, key);
    expect(connect(graph, a.id, "main", b.id, "main", TYPES)).toBe(false);
    expect(graph.definition.edges).toHaveLength(1);
    expect(graph.definition.edges[0].disabled).toBe(true);
  });

  test("an old definition with disabled false loads as on", () => {
    const graph = createGraph({ ...EMPTY, nodes: [], edges: [{ from: "a", output: "main", to: "b", input: "main", disabled: false }] });
    expect(switchEdge(graph, "a:main->b:main")).toBe(true);
    expect(graph.definition.edges[0].disabled).toBe(true);
  });
});

describe("disabled false (review of plan 10, M5)", () => {
  test("is dropped on loading, so off and on again leaves nothing to save", () => {
    const loaded = { ...EMPTY, edges: [{ from: "a", output: "main", to: "b", input: "main", disabled: false }] };
    const graph = createGraph(loaded);
    expect("disabled" in graph.definition.edges[0]).toBe(false);
    switchEdge(graph, "a:main->b:main");
    switchEdge(graph, "a:main->b:main");
    expect(isDirty(graph)).toBe(false);
  });
});

describe("the settings of how a step handles a failure (design of runs, B2)", () => {
  test("sets and clears a setting, one step of undo each", () => {
    const graph = createGraph({ nodes: [{ id: "a", name: "A", type: "set", position: [0, 0], params: {}, settings: {} }],
      edges: [] });
    expect(setSetting(graph, "a", "on_error", "continue")).toBe(true);
    expect(setSetting(graph, "a", "on_error", "continue")).toBe(false);
    expect(setSetting(graph, "a", "retry", { max: 2, wait_seconds: 5 })).toBe(true);
    expect(graph.definition.nodes[0].settings).toEqual({ on_error: "continue", retry: { max: 2, wait_seconds: 5 } });
    expect(setSetting(graph, "a", "on_error", null)).toBe(true);
    expect(graph.definition.nodes[0].settings).toEqual({ retry: { max: 2, wait_seconds: 5 } });
    undo(graph);
    expect(graph.definition.nodes[0].settings.on_error).toBe("continue");
  });

  test("a step whose failed items go to the output Error has it, and its connection goes with it (audit of 24. 12.)", () => {
    const types = { set: { inputs: ["main"], outputs: ["main"], params: [] } };
    const step = (id) => ({ id, name: id, type: "set", position: [0, 0], params: {}, settings: {} });
    const graph = createGraph({ nodes: [step("a"), step("b")], edges: [] });
    expect(connect(graph, "a", "error", "b", "main", types)).toBe(false);
    setSetting(graph, "a", "on_error", "error_output", types);
    expect(connect(graph, "a", "error", "b", "main", types)).toBe(true);
    replace(graph, graph.definition, types);  // an import, a merge, a version put back
    expect(graph.definition.edges).toHaveLength(1);
    setSetting(graph, "a", "on_error", null, types);
    expect(graph.definition.edges).toEqual([]);
  });
});

describe("a step's credential (plan 21)", () => {
  test("credentials a save may not keep are taken off their steps, in one step of undo (plan 87)", () => {
    const graph = createGraph({ nodes: ["a", "b", "c"].map((id) => ({ id, name: id, type: "httpRequest", params: {},
      credentials: { auth: 7, other: 8 }, settings: {} })), edges: [] });
    const slots = [{ node_id: "a", field: "auth" }, { node_id: "b", field: "auth" }, { node_id: "b", field: "other" },
      { node_id: "gone", field: "auth" }, { node_id: "c", field: "nothing" }];
    expect(takeOffCredentials(graph, slots)).toBe(true);
    const left = () => graph.definition.nodes.map((node) => node.credentials);
    expect(left()).toEqual([{ other: 8 }, {}, { auth: 7, other: 8 }]);
    expect(takeOffCredentials(graph, slots)).toBe(false);
    undo(graph);
    expect(left()).toEqual([{ auth: 7, other: 8 }, { auth: 7, other: 8 }, { auth: 7, other: 8 }]);
  });

  test("is set in its slot by its id, undone, and taken away with null", () => {
    const graph = createGraph(EMPTY);
    const call = addNode(graph, TYPES.httpRequest, { x: 0, y: 0 });
    expect(setCredential(graph, call.id, "auth", 7)).toBe(true);
    expect(findNode(graph, call.id).credentials).toEqual({ auth: 7 });
    expect(setCredential(graph, call.id, "auth", 7)).toBe(false);
    undo(graph);
    expect(findNode(graph, call.id).credentials || {}).toEqual({});
    setCredential(graph, call.id, "auth", 7);
    expect(setCredential(graph, call.id, "auth", null)).toBe(true);
    expect(findNode(graph, call.id).credentials).toEqual({});
  });
});

describe("a step turned off (the owner, 4. 12.)", () => {
  test("off, on and back by undo, each a change; only true is written", () => {
    const graph = createGraph({ nodes: [], edges: [] });
    const step = addNode(graph, TYPES.httpRequest, { x: 0, y: 0 });
    markSaved(graph);
    expect(switchSteps(graph, [step.id])).toBe(true);
    expect(graph.definition.nodes[0].settings.disabled).toBe(true);
    expect(isDirty(graph)).toBe(true);
    expect(switchSteps(graph, [step.id])).toBe(true);
    expect("disabled" in graph.definition.nodes[0].settings).toBe(false);
    expect(isDirty(graph)).toBe(false);
    undo(graph);
    expect(graph.definition.nodes[0].settings.disabled).toBe(true);
    expect(switchSteps(graph, ["nothing"])).toBe(false);
  });

  test("a package turned off whole keeps its ends on: no save takes them off", () => {
    const step = (id, type) => ({ id, name: id, type, type_version: 1, position: [0, 0], params: {}, credentials: {}, settings: {}, package: "p" });
    const graph = createGraph({ nodes: [step("in", "packageInput"), step("work", "set"), step("out", "packageOutput")], edges: [], packages: [{ id: "p", name: "P" }] });
    expect(switchSteps(graph, ["in", "work", "out"])).toBe(true);
    expect(graph.definition.nodes.filter((node) => node.settings.disabled).map((node) => node.id)).toEqual(["work"]);
    expect(switchSteps(graph, ["in", "out"])).toBe(false);
  });

  test("off and on again leaves a step without settings as it was (review of 4. 12., M4)", () => {
    const graph = createGraph({ nodes: [{ id: "h", name: "Call", type: "httpRequest", type_version: 1,
      position: [0, 0], params: {}, credentials: {} }], edges: [] });
    markSaved(graph);
    switchSteps(graph, ["h"]);
    switchSteps(graph, ["h"]);
    expect(isDirty(graph)).toBe(false);
    expect("settings" in graph.definition.nodes[0]).toBe(false);
  });
});

describe("several steps turned off or on at once (the owner, 7. 12.)", () => {
  function three() {
    return createGraph({ nodes: ["a", "b", "c"].map((id) => ({ id, name: id, type: "set", type_version: 1,
      position: [0, 0], params: {}, settings: {} })), edges: [] });
  }

  test("all off when one of them is on, all on when all are off, one Undo", () => {
    const graph = three();
    graph.definition.nodes[0].settings.disabled = true;
    expect(switchSteps(graph, ["a", "b"])).toBe(true);
    expect(graph.definition.nodes.map((node) => Boolean(node.settings.disabled))).toEqual([true, true, false]);
    switchSteps(graph, ["a", "b"]);
    expect(graph.definition.nodes.map((node) => Boolean(node.settings.disabled))).toEqual([false, false, false]);
    undo(graph);
    expect(graph.definition.nodes.map((node) => Boolean(node.settings.disabled))).toEqual([true, true, false]);
  });
});

describe("a step's neighbours in the flow (the owner, 7. 12.: back and forward in a step's window)", () => {
  test("the steps before it and after it, top first; a loop's way back is no step before", () => {
    const node = (id, x, y) => ({ id, name: id.toUpperCase(), type: "set", type_version: 1, position: [x, y], params: {},
      credentials: {}, settings: {} });
    const edge = (from, to, output = "main") => ({ from, output, to, input: "main" });
    const definition = { nodes: [node("a", 0, 0), node("b", 0, 200), node("i", 300, 100), node("t", 600, 0),
      node("f", 600, 300)], edges: [edge("b", "i"), edge("a", "i"), edge("i", "f", "false"), edge("i", "t", "true")] };
    expect(neighbours(definition, "i")).toEqual({ before: [{ id: "a", name: "A" }, { id: "b", name: "B" }],
      after: [{ id: "t", name: "T" }, { id: "f", name: "F" }] });
    expect(neighbours(definition, "a")).toEqual({ before: [], after: [{ id: "i", name: "I" }] });
    expect(neighbours(definition, "nope")).toEqual({ before: [], after: [] });
    definition.edges.push(edge("i", "i"));  // a step that leads to itself is not its own neighbour
    expect(neighbours(definition, "i").after.map((one) => one.id)).toEqual(["t", "f"]);
    definition.nodes.push({ ...node("l", 900, 0), type: "loop" });
    definition.edges.push(edge("t", "l"), edge("l", "f", "batch"), { ...edge("f", "l"), input: "back" });
    expect(neighbours(definition, "l")).toEqual({ before: [{ id: "t", name: "T" }], after: [{ id: "f", name: "F" }] });
    expect(neighbours(definition, "f").after).toEqual([]);
  });
});

// --- audit of 24. 12. 2026, area A12 ---------------------------------------------------------------------------------

const step = (id, name, type = "set", params = {}, x = 0) => ({ id, name, type, type_version: 1, position: [x, 0], params,
  credentials: {}, settings: {} });

describe("a step renamed", () => {
  test("goes on being read by every expression that named it, in the same step of undo", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "Order"), step("b", "Call", "httpRequest",
      { url: '{{ steps["Order"][0].id }}', query: [{ name: "x", value: "{{ steps['Order'][0].x }}" }] }),
    step("c", "Script", "code", { code: 'return steps["Order"];' })] });
    expect(rename(graph, "a", 'The "best" order')).toBe(true);
    const read = 'steps["The \\"best\\" order"]';
    expect(findNode(graph, "b").params).toEqual({ url: `{{ ${read}[0].id }}`, query: [{ name: "x", value: `{{ ${read}[0].x }}` }] });
    expect(findNode(graph, "c").params.code).toBe(`return ${read};`);
    undo(graph);
    expect(findNode(graph, "b").params.url).toBe('{{ steps["Order"][0].id }}');
  });

  test("has a name the server takes: no space or character nobody sees, 100 letters with its number", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "A"), step("b", "é".repeat(100)), step("c", "C")] });
    rename(graph, "a", " Pay 5\u00a0000\tKč\u200b ");
    expect(findNode(graph, "a").name).toBe("Pay 5 000 Kč");
    expect(rename(graph, "a", "\u200b \u00a0")).toBe(false);
    expect(uniqueName(graph, "é".repeat(120))).toBe(`${"é".repeat(98)} 2`);
    rename(graph, "c", "😀".repeat(61));  // a letter of two halves is never cut in two
    expect(findNode(graph, "c").name).toBe("😀".repeat(60));
  });
});

describe("the version a content stands on", () => {
  test("goes with it through Undo and Redo", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "Mine")] }, 2);
    replace(graph, { ...EMPTY, nodes: [step("a", "Mine"), step("b", "Theirs")] }, null, 3);  // a merge
    expect(graph.base).toBe(3);
    undo(graph);
    expect(graph.base).toBe(2);
    redo(graph);
    expect(graph.base).toBe(3);
  });

  test("a save is of what was sent, not of what was changed meanwhile; all made on that version stands on the new one", () => {
    const graph = createGraph(EMPTY, 2);
    replace(graph, { ...EMPTY, nodes: [step("a", "Merged")] }, null, 3);
    addNode(graph, TYPES.if, { x: 300, y: 0 });
    const sent = now(graph);
    const late = addNode(graph, TYPES.httpRequest, { x: 600, y: 0 });
    markSaved(graph, sent, 4);
    expect([graph.base, isDirty(graph)]).toEqual([4, true]);
    undo(graph);
    expect([findNode(graph, late.id), isDirty(graph), graph.base]).toEqual([undefined, false, 4]);
    undo(graph);
    expect(graph.base).toBe(4);
    undo(graph);  // before the merge: version 3 is not in it
    expect(graph.base).toBe(2);
  });

  test("a draft that comes back is the beginning of the history; what is saved stays known", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "Saved")] }, 5);
    openDraft(graph, { ...EMPTY, nodes: [step("a", "Draft")], edges: [{ from: "a", output: "gone", to: "a", input: "main" }] }, 4,
      { set: { type: "set", inputs: ["main"], outputs: ["main"], params: [] } });
    expect([undo(graph), graph.base, isDirty(graph)]).toEqual([false, 4, true]);
    expect(graph.definition.edges).toEqual([]);  // no save takes it, and the canvas shows none
    expect(savedDefinition(graph).nodes[0].name).toBe("Saved");
    savedIs(graph, { nodes: [step("a", "Draft")], edges: [], engine_version: 1, settings: {} });
    expect(savedDefinition(graph).nodes[0].name).toBe("Draft");
  });
});

describe("the memory of Undo", () => {
  test("keeps as many steps as fit in its size, always one", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "A", "code", { code: "x".repeat(12_000_000) })] });
    for (let x = 1; x < 9; x += 1) moveAll(graph, { a: [x, 0] });
    expect(graph.past.length).toBe(4);
    expect(undo(graph)).toBe(true);
  });

  test("a move of several steps by less than a pixel is no change", () => {
    const graph = createGraph({ ...EMPTY, nodes: [step("a", "A"), step("b", "B")] });
    expect(moveAll(graph, { a: [0.3, 0.2], b: [-0.4, 0] })).toBe(false);
    expect(moveAll(graph, { a: [0.3, 0.2], b: [10.6, 0] })).toBe(true);
    expect(findNode(graph, "b").position).toEqual([11, 0]);
  });
});

describe("what no save takes is not made (definitions.py)", () => {
  const set = { type: "set", group: "data", label: "Set", inputs: ["main"], outputs: ["main"], params: [] };
  const types = { set, loop: { ...set, type: "loop", inputs: ["main", "back"], outputs: ["batch", "done"] } };
  const lead = (from, to, output = "main", input = "main") => ({ from, output, to, input });

  test("a connection says why it may not be: across a frame, into a batch from outside, round in a circle", () => {
    const graph = createGraph({ ...EMPTY, packages: [{ id: "p", name: "P" }],
      nodes: [step("m", "M"), step("l", "L", "loop"), step("b", "B"), step("d", "D"), { ...step("i", "I"), package: "p" }],
      edges: [lead("m", "l"), lead("l", "b", "batch"), lead("l", "d", "done"), lead("b", "l", "main", "back")] });
    expect(whyNot(graph, lead("m", "i"), types)).toMatch("into or out of a package");
    expect(whyNot(graph, lead("i", "m"), types)).toMatch("into or out of a package");
    expect(whyNot(graph, lead("m", "b"), types)).toMatch("only from the batch's steps");
    expect(whyNot(graph, lead("b", "d"), types)).toMatch("only from the batch's steps");  // the batch would go on there
    expect(whyNot(graph, lead("b", "m"), types)).toMatch("round in a circle");
    expect(whyNot(graph, lead("d", "l", "main", "back"), types)).toMatch("The way back");
    expect(whyNot(graph, lead("m", "l"), types)).toBe("");  // there already
    expect(whyNot(graph, lead("m", "d"), types)).toBe(null);
    expect(connect(graph, "m", "main", "b", "main", types)).toBe(false);
  });

  test("a step added from a step of a package is made in it, connected; one that cannot be there stays out, alone", () => {
    const graph = createGraph({ ...EMPTY, packages: [{ id: "p", name: "P" }], nodes: [{ ...step("i", "I"), package: "p" }] });
    const link = { node: "i", handle: "main", side: "source" };
    const inside = addNode(graph, set, { x: 300, y: 0 }, { link, types, into: "p" });
    expect([inside.package, graph.definition.edges.length]).toEqual(["p", 1]);
    const outside = addNode(graph, types.loop, { x: 600, y: 0 }, { link, types });
    expect(["package" in outside, graph.definition.edges.length]).toEqual([false, 1]);
  });

  test("the 501st step is none", () => {
    const graph = createGraph({ ...EMPTY, nodes: Array.from({ length: LIMITS.steps }, (_, n) => step(`s${n}`, `S${n}`, "set", {}, n * 300)) });
    expect(addNode(graph, set, { x: 0, y: 500 })).toBe(null);
    expect(graph.past.length).toBe(0);
  });

  test("a step added where one lies already goes aside of it", () => {
    const graph = createGraph(EMPTY);
    const places = [0, 1, 2].map(() => addNode(graph, set, { x: 145, y: 2 }).position);
    expect(places).toEqual([[145, 2], [185, 42], [225, 82]]);
  });
});
