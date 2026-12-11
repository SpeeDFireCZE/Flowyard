// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's graph (design of the editor, E2): adding, moving, connecting and removing steps,
// unique names, undo and redo, and whether something changed since the last save.
import { describe, expect, test } from "vitest";
import { addNode, chosenDefinition, connect, neighbours, pasteDefinition, rename, copySteps, createGraph, edgeKey, findNode, isDirty, markSaved, moveNode, pasteSteps, redo, remove, switchSteps,
  setCredential,
  setSetting, switchEdge, switchStep, toDefinition, undo }
  from "./graph.js";

const TYPES = {
  manualTrigger: { type: "manualTrigger", label: "Manual trigger", inputs: [], outputs: ["main"], params: [] },
  httpRequest: { type: "httpRequest", label: "HTTP Request", inputs: ["main"], outputs: ["main"],
    params: [{ name: "method", default: "GET" }, { name: "query", default: [] }] },
  if: { type: "if", label: "IF", inputs: ["main"], outputs: ["true", "false"], params: [] },
};
const EMPTY = { engine_version: 1, nodes: [], edges: [], settings: {} };

describe("graph", () => {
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
    const after = addNode(graph, TYPES.httpRequest, { x: 400, y: 0 }, { node: branch.id, handle: "false", side: "source" }, TYPES);
    expect(toDefinition(graph).edges).toEqual([{ from: branch.id, output: "false", to: after.id, input: "main" }]);
    const before = addNode(graph, TYPES.if, { x: 400, y: 200 }, { node: after.id, handle: "main", side: "target" }, TYPES);
    expect(toDefinition(graph).edges[1]).toEqual({ from: before.id, output: "true", to: after.id, input: "main" });
    undo(graph);
    expect(toDefinition(graph).nodes.map((node) => node.id)).toEqual([start.id, branch.id, after.id]);
    expect(toDefinition(graph).edges).toHaveLength(1);
    const trigger = addNode(graph, TYPES.manualTrigger, { x: 0, y: 300 }, { node: after.id, handle: "main", side: "source" }, TYPES);
    expect(findNode(graph, trigger.id)).toBeTruthy(); // a trigger takes no input: added, not connected
    expect(toDefinition(graph).edges).toHaveLength(1);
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
    expect(toDefinition(graph).edges).toEqual([{ from: start.id, output: "main", to: call.id, input: "main" }]);
  });

  test("removing a step removes its connections", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const call = addNode(graph, TYPES.httpRequest, { x: 200, y: 0 });
    connect(graph, start.id, "main", call.id, "main", TYPES);
    remove(graph, { nodes: [call.id], edges: [] });
    expect(toDefinition(graph).nodes.map((node) => node.id)).toEqual([start.id]);
    expect(toDefinition(graph).edges).toEqual([]);
  });

  test("a connection alone can be removed by its key", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    const call = addNode(graph, TYPES.httpRequest, { x: 200, y: 0 });
    connect(graph, start.id, "main", call.id, "main", TYPES);
    remove(graph, { nodes: [], edges: [edgeKey(toDefinition(graph).edges[0])] });
    expect(toDefinition(graph).nodes).toHaveLength(2);
    expect(toDefinition(graph).edges).toEqual([]);
  });

  test("undo and redo restore exactly, and a new change forgets the redo", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    moveNode(graph, start.id, { x: 50, y: 60 });
    const moved = JSON.stringify(toDefinition(graph));
    undo(graph);
    expect(toDefinition(graph).nodes[0].position).toEqual([0, 0]);
    redo(graph);
    expect(JSON.stringify(toDefinition(graph))).toBe(moved);
    undo(graph);
    addNode(graph, TYPES.httpRequest, { x: 1, y: 1 });
    expect(redo(graph)).toBe(false);
  });

  test("a move to the same place is no change", () => {
    const graph = createGraph(EMPTY);
    const start = addNode(graph, TYPES.manualTrigger, { x: 0, y: 0 });
    markSaved(graph);
    moveNode(graph, start.id, { x: 0.2, y: -0.3 });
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

describe("a step's name (the owner, 7. 12.)", () => {
  test("is cut to 60 characters when it is renamed", () => {
    const node = { id: "s", name: "Set", type: "set", type_version: 1, position: [0, 0], params: {}, credentials: {},
      settings: {} };
    const graph = createGraph({ engine_version: 1, nodes: [node], edges: [], settings: {} });
    rename(graph, node.id, "x".repeat(90));
    expect(findNode(graph, node.id).name).toBe("x".repeat(60));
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
    return { graph, a, b, key: edgeKey(toDefinition(graph).edges[0]) };
  }

  test("off, on and back by undo, each a change", () => {
    const { graph, key } = two();
    expect(switchEdge(graph, key)).toBe(true);
    expect(toDefinition(graph).edges[0].disabled).toBe(true);
    expect(isDirty(graph)).toBe(true);
    expect(switchEdge(graph, key)).toBe(true);
    expect("disabled" in toDefinition(graph).edges[0]).toBe(false); // only true is written
    expect(isDirty(graph)).toBe(false);
    undo(graph);
    expect(toDefinition(graph).edges[0].disabled).toBe(true);
  });

  test("an unknown connection changes nothing; drawing it again keeps it off", () => {
    const { graph, a, b, key } = two();
    const steps = graph.past.length;
    expect(switchEdge(graph, "x:main->y:main")).toBe(false);
    expect(graph.past.length).toBe(steps); // no step of undo
    switchEdge(graph, key);
    expect(connect(graph, a.id, "main", b.id, "main", TYPES)).toBe(false);
    expect(toDefinition(graph).edges).toHaveLength(1);
    expect(toDefinition(graph).edges[0].disabled).toBe(true);
  });

  test("an old definition with disabled false loads as on", () => {
    const graph = createGraph({ ...EMPTY, nodes: [], edges: [{ from: "a", output: "main", to: "b", input: "main", disabled: false }] });
    expect(switchEdge(graph, "a:main->b:main")).toBe(true);
    expect(toDefinition(graph).edges[0].disabled).toBe(true);
  });
});

describe("disabled false (review of plan 10, M5)", () => {
  test("is dropped on loading, so off and on again leaves nothing to save", () => {
    const loaded = { ...EMPTY, edges: [{ from: "a", output: "main", to: "b", input: "main", disabled: false }] };
    const graph = createGraph(loaded);
    expect("disabled" in toDefinition(graph).edges[0]).toBe(false);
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
    expect(toDefinition(graph).nodes[0].settings).toEqual({ on_error: "continue", retry: { max: 2, wait_seconds: 5 } });
    expect(setSetting(graph, "a", "on_error", null)).toBe(true);
    expect(toDefinition(graph).nodes[0].settings).toEqual({ retry: { max: 2, wait_seconds: 5 } });
    undo(graph);
    expect(toDefinition(graph).nodes[0].settings.on_error).toBe("continue");
  });
});

describe("a step's credential (plan 21)", () => {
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

describe("copy and paste (TODO, 3. 12.)", () => {
  const TYPED = { ...TYPES, webhookTrigger: { type: "webhookTrigger", label: "Webhook", inputs: [], outputs: ["main"],
    params: [{ name: "path", default: "" }] } };

  function made() {
    const graph = createGraph(EMPTY);
    const hook = addNode(graph, TYPED.webhookTrigger, { x: 0, y: 0 });
    hook.params.path = "orders";
    const call = addNode(graph, TYPED.httpRequest, { x: 300, y: 0 });
    const other = addNode(graph, TYPED.if, { x: 600, y: 0 });
    connect(graph, hook.id, "main", call.id, "main", TYPED);
    connect(graph, call.id, "main", other.id, "main", TYPED);
    call.settings = { on_failure: { run: "step", node: hook.id } };
    return { graph, hook, call, other };
  }

  test("copied steps come back with new ids and names, moved aside, with the connections between them only", () => {
    const { graph, hook, call } = made();
    const text = copySteps(graph, [hook.id, call.id]);
    const added = pasteSteps(graph, text, TYPED);
    expect(added.length).toBe(2);
    const [newHook, newCall] = added.map((id) => findNode(graph, id));
    expect([newHook.name, newCall.name]).toEqual(["Webhook 2", "HTTP Request 2"]);
    expect([newHook.id, newCall.id]).not.toContain(hook.id);
    expect(newCall.position).toEqual([340, 40]);
    expect(graph.definition.edges.filter((edge) => added.includes(edge.from) || added.includes(edge.to)))
      .toEqual([{ from: newHook.id, output: "main", to: newCall.id, input: "main" }]);
    expect(newCall.settings.on_failure.node).toBe(newHook.id); // a step it names, copied too: the copy
    expect(newHook.params.path).toBe("orders-2"); // a webhook's path of its own
    expect(undo(graph)).toBe(true);
    expect(graph.definition.nodes.length).toBe(3); // one undo takes the paste
  });

  test("a file's steps are pasted as copied ones, never with a credential (plan 78)", () => {
    const { graph, hook, call } = made();
    call.credentials = { auth: 7 };
    const file = chosenDefinition(graph, [hook.id, call.id]);
    expect(file.nodes.map((node) => node.id)).toEqual([hook.id, call.id]);
    expect(file.edges).toEqual([{ from: hook.id, output: "main", to: call.id, input: "main" }]);
    const added = pasteDefinition(graph, file, TYPED, { x: 1000, y: 500 });
    expect(added.length).toBe(2);
    const [, newCall] = added.map((id) => findNode(graph, id));
    expect(newCall.credentials).toEqual({}); // a file is never this editor's copy
    expect(graph.definition.edges.filter((edge) => added.includes(edge.from)).length).toBe(1);
    expect(undo(graph)).toBe(true);
    expect(graph.definition.nodes.length).toBe(3); // one undo takes the file's steps
    expect(pasteDefinition(graph, { nodes: [], edges: [] }, TYPED)).toEqual([]);
  });

  test("the chosen steps as a file take no package (plan 78)", () => {
    const { graph, hook, call } = made();
    call.package = "p1";
    const file = chosenDefinition(graph, [hook.id, call.id]);
    expect(file.nodes.every((node) => !("package" in node))).toBe(true);
    expect(file.engine_version).toBe(1);
    expect(chosenDefinition(graph, [])).toBe(null);
  });

  test("text that is no copy of Flowyard's steps, or steps it does not know, is no paste", () => {
    const { graph } = made();
    for (const text of ["", "hello", "{}", JSON.stringify({ flowyard: "steps", nodes: [{ id: "x", type: "evil" }], edges: [] })]) {
      expect(pasteSteps(graph, text, TYPED)).toEqual([]);
    }
    expect(graph.definition.nodes.length).toBe(3);
    expect(copySteps(graph, [])).toBe(null);
  });
});

describe("a paste from elsewhere (review of 3. 12., 7)", () => {
  const ORIGIN = "https://flowyard.example.com";

  test("steps with one id twice, or too many connections, are no paste", () => {
    const graph = createGraph(EMPTY);
    const step = { id: "a", name: "A", type: "if", type_version: 1, position: [0, 0], params: {}, credentials: {}, settings: {} };
    expect(pasteSteps(graph, JSON.stringify({ flowyard: "steps", origin: ORIGIN, nodes: [step, { ...step, name: "B" }],
      edges: [] }), TYPES, ORIGIN)).toEqual([]);
    const many = Array.from({ length: 1001 }, () => ({ from: "a", output: "true", to: "a", input: "main" }));
    expect(pasteSteps(graph, JSON.stringify({ flowyard: "steps", origin: ORIGIN, nodes: [step], edges: many }), TYPES, ORIGIN))
      .toEqual([]);
  });

  test("credentials come along within one instance only", () => {
    const graph = createGraph(EMPTY);
    const call = addNode(graph, TYPES.httpRequest, { x: 0, y: 0 });
    setCredential(graph, call.id, "auth", 7);
    const text = copySteps(graph, [call.id], ORIGIN);
    const here = pasteSteps(graph, text, TYPES, ORIGIN);
    const there = pasteSteps(graph, text, TYPES, "https://other.example.com");
    expect(findNode(graph, here[0]).credentials).toEqual({ auth: 7 });
    expect(findNode(graph, there[0]).credentials).toEqual({});
  });

  test("a pasted Form start gets a path of its own too (review of plan 29, 2)", () => {
    const graph = createGraph(EMPTY);
    const types = { ...TYPES, formTrigger: { type: "formTrigger", label: "Form start", inputs: [], outputs: ["main"],
      params: [{ name: "path", default: "" }] } };
    const start = addNode(graph, types.formTrigger, { x: 0, y: 0 });
    start.params.path = "orders";
    const [pasted] = pasteSteps(graph, copySteps(graph, [start.id]), types);
    expect(findNode(graph, pasted).params.path).toBe("orders-2");
  });
});


describe("a step turned off (the owner, 4. 12.)", () => {
  test("off, on and back by undo, each a change; only true is written", () => {
    const graph = createGraph({ nodes: [], edges: [] });
    const step = addNode(graph, TYPES.httpRequest, { x: 0, y: 0 });
    markSaved(graph);
    expect(switchStep(graph, step.id)).toBe(true);
    expect(toDefinition(graph).nodes[0].settings.disabled).toBe(true);
    expect(isDirty(graph)).toBe(true);
    expect(switchStep(graph, step.id)).toBe(true);
    expect("disabled" in toDefinition(graph).nodes[0].settings).toBe(false);
    expect(isDirty(graph)).toBe(false);
    undo(graph);
    expect(toDefinition(graph).nodes[0].settings.disabled).toBe(true);
    expect(switchStep(graph, "nothing")).toBe(false);
  });

  test("off and on again leaves a step without settings as it was (review of 4. 12., M4)", () => {
    const graph = createGraph({ nodes: [{ id: "h", name: "Call", type: "httpRequest", type_version: 1,
      position: [0, 0], params: {}, credentials: {} }], edges: [] });
    markSaved(graph);
    switchStep(graph, "h");
    switchStep(graph, "h");
    expect(isDirty(graph)).toBe(false);
    expect("settings" in toDefinition(graph).nodes[0]).toBe(false);
  });
});

test("a Webhook saved with Require a token reads as Token (plan 40), and the editor is not changed by it", () => {
  const graph = createGraph({ nodes: [{ id: "w", name: "Hook", type: "webhookTrigger", type_version: 1, position: [0, 0],
    params: { path: "a", require_token: true } }], edges: [] });
  expect(toDefinition(graph).nodes[0].params).toEqual({ path: "a", auth: "token" });
  expect(isDirty(graph)).toBe(false);
});

describe("paste where the reader aims (the owner, 7. 12.)", () => {
  test("the pasted steps keep their shape, centred on the point given", () => {
    const types = { set: { type: "set", group: "data", inputs: ["main"], outputs: ["main"], label: "Set", params: [] } };
    const from = createGraph({ nodes: [
      { id: "a", name: "A", type: "set", type_version: 1, position: [0, 0], params: {}, credentials: {}, settings: {} },
      { id: "b", name: "B", type: "set", type_version: 1, position: [300, 100], params: {}, credentials: {}, settings: {} }],
    edges: [] });
    const text = copySteps(from, ["a", "b"], "https://x");
    const into = createGraph({ nodes: [], edges: [] });
    const added = pasteSteps(into, text, types, "https://x", { x: 1000, y: 500 });
    const placed = added.map((id) => findNode(into, id).position);
    expect(placed[1][0] - placed[0][0]).toBe(300);  // the shape kept
    expect(placed[1][1] - placed[0][1]).toBe(100);
    const middle = [(placed[0][0] + placed[1][0] + 220) / 2, (placed[0][1] + placed[1][1] + 72) / 2];
    expect(Math.abs(middle[0] - 1000)).toBeLessThanOrEqual(1);
    expect(Math.abs(middle[1] - 500)).toBeLessThanOrEqual(1);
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
  });
});
