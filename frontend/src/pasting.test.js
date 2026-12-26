// SPDX-License-Identifier: AGPL-3.0-or-later
// Copy and paste of steps (TODO, 3. 12.), steps from a file and to one (plan 78), and what a paste puts right or leaves
// out, and tells (audit of 24. 12. 2026, area A12).
import { describe, expect, test } from "vitest";
import { addNode, connect, createGraph, findNode, rename, setCredential, undo } from "./graph.js";
import { chosenDefinition, copiedIn, copySteps, putIn, readSteps } from "./pasting.js";

const HERE = "https://flowyard.example.com";
const param = (name, value, kind = "text") => ({ name, kind, default: value });
const START = { inputs: [], outputs: ["main"], group: "trigger" };
const STEP = { inputs: ["main"], outputs: ["main"], group: "data", params: [] };
const TYPES = {
  manualTrigger: { ...START, type: "manualTrigger", label: "Manual trigger", params: [] },
  webhookTrigger: { ...START, type: "webhookTrigger", label: "Webhook", params: [param("path", "")] },
  jiraTrigger: { ...START, type: "jiraTrigger", label: "Jira: event", params: [param("path", "")] },
  formTrigger: { ...START, type: "formTrigger", label: "Form start", params: [param("path", "")] },
  httpRequest: { ...STEP, type: "httpRequest", label: "HTTP Request", credentials: [{ name: "auth", types: ["bearer"] }],
    params: [param("method", "GET"), param("url", "")] },
  set: { ...STEP, type: "set", label: "Set", params: [param("fields", [], "pairs")] },
  if: { ...STEP, type: "if", label: "IF", outputs: ["true", "false"] },
  switch: { ...STEP, type: "switch", label: "Switch", outputs: ["other"], counted_outputs: "cases",
    params: [param("cases", [{ id: "1", value: "" }], "rows")] },
  approval: { ...STEP, type: "approval", label: "Approval", params: [param("approvers", [], "people")] },
  runWorkflow: { ...STEP, type: "runWorkflow", label: "Run a workflow", params: [param("workflow", null, "workflow")] },
  runPackage: { ...STEP, type: "runPackage", label: "Run package", params: [param("package", "", "package")] },
};
const EMPTY = { engine_version: 1, nodes: [], edges: [], settings: {} };
const node = (id, type, params = {}, more = {}) => ({ id, name: id, type, type_version: 1, position: [0, 0], params,
  credentials: {}, settings: {}, ...more });
const lead = (from, to, output = "main") => ({ from, output, to, input: "main" });

// The steps `ids` copied and pasted as the editor does it: what putIn says.
function paste(from, ids, { into = from, origin = HERE, at = null, text = null } = {}) {
  const copied = copiedIn(text ?? JSON.stringify(copySteps(from, ids, HERE)));
  if (!copied) return null;
  const found = readSteps(copied, TYPES);
  return found.problem ? found : putIn(into, found, TYPES, { origin, at });
}

describe("copy and paste", () => {
  function made() {
    const graph = createGraph(EMPTY);
    const hook = addNode(graph, TYPES.webhookTrigger, { x: 0, y: 0 });
    hook.params.path = "orders";
    const call = addNode(graph, TYPES.httpRequest, { x: 300, y: 0 });
    const other = addNode(graph, TYPES.if, { x: 600, y: 0 });
    connect(graph, hook.id, "main", call.id, "main", TYPES);
    connect(graph, call.id, "main", other.id, "main", TYPES);
    call.settings = { on_failure: { run: "step", node: hook.id } };
    return { graph, hook, call, other };
  }

  test("copied steps come back with new ids and names, moved aside, with the connections between them only", () => {
    const { graph, hook, call } = made();
    const done = paste(graph, [hook.id, call.id]);
    const [newHook, newCall] = done.ids.map((id) => findNode(graph, id));
    expect([newHook.name, newCall.name]).toEqual(["Webhook 2", "HTTP Request 2"]);
    expect([newHook.id, newCall.id]).not.toContain(hook.id);
    expect(newCall.position).toEqual([340, 40]);
    expect(graph.definition.edges.filter((edge) => done.ids.includes(edge.from) || done.ids.includes(edge.to)))
      .toEqual([{ from: newHook.id, output: "main", to: newCall.id, input: "main" }]);
    expect(newCall.settings.on_failure.node).toBe(newHook.id); // a step it names, copied too: the copy
    expect(done).toMatchObject({ paths: [{ name: "Webhook 2", path: "orders-2" }], left: 0 });
    expect(undo(graph)).toBe(true);
    expect(graph.definition.nodes.length).toBe(3); // one undo takes the paste
  });

  test("a copied step reads the copy of the step it names, not the original", () => {
    const graph = createGraph({ ...EMPTY, nodes: [node("Order", "set"), node("Call", "httpRequest",
      { url: '{{ steps["Order"][0].id }}{{ steps["Elsewhere"][0].id }}' })] });
    const [, call] = paste(graph, ["Order", "Call"]).ids;
    expect(findNode(graph, call).params.url).toBe('{{ steps["Order 2"][0].id }}{{ steps["Elsewhere"][0].id }}');
    const [alone] = paste(graph, ["Call"]).ids;
    expect(findNode(graph, alone).params.url).toMatch('steps["Order"][0].id');
  });

  test("a second paste at the same place goes aside of the first (a schedule nobody saw ran too)", () => {
    const { graph, hook, call } = made();
    const places = [1, 2, 3].map(() => paste(graph, [hook.id, call.id], { at: { x: 1000, y: 500 } }).ids
      .map((id) => findNode(graph, id).position));
    expect(new Set(places.map(([first]) => first.join())).size).toBe(3);
    expect(places.every(([first, second]) => second[0] - first[0] === 300)).toBe(true);
  });

  test("the pasted steps keep their shape, centred on the point given (the owner, 7. 12.)", () => {
    const from = createGraph({ ...EMPTY, nodes: [node("a", "set"), node("b", "set", {}, { position: [300, 100] })] });
    const into = createGraph(EMPTY);
    const [one, two] = paste(from, ["a", "b"], { into, at: { x: 1000, y: 500 } }).ids.map((id) => findNode(into, id).position);
    expect([two[0] - one[0], two[1] - one[1]]).toEqual([300, 100]);
    expect([(one[0] + two[0] + 220) / 2, (one[1] + two[1] + 72) / 2]).toEqual([1000, 500]);
  });

  test("a start cut and pasted keeps its address; only one another start has gets a number", () => {
    const graph = createGraph({ ...EMPTY, nodes: [node("Orders", "webhookTrigger", { path: "orders" }),
      node("Issue", "jiraTrigger", { path: "/Orders-2/" }), node("Ask", "formTrigger", { path: "report-2026" })] });
    const elsewhere = createGraph(EMPTY);
    const pathOf = (into, name) => into.definition.nodes.find((one) => one.name === name).params.path;
    const all = paste(graph, ["Orders", "Issue", "Ask"], { into: elsewhere });
    expect([all.paths, pathOf(elsewhere, "Orders"), pathOf(elsewhere, "Ask")]).toEqual([[], "orders", "report-2026"]);
    // a call of Jira comes to the same address as one of a webhook, a form has its own
    expect(paste(graph, ["Orders", "Issue", "Ask"]).paths).toEqual([{ name: "Orders 2", path: "orders-3" },
      { name: "Issue 2", path: "Orders-4" }, { name: "Ask 2", path: "report-2026-2" }]);
  });

  test("text that is no copy of steps is nothing; a copy that cannot be put in says why", () => {
    const graph = createGraph(EMPTY);
    for (const text of ["", "hello", "{}", "[1]", '"steps"', "steps {"]) expect(paste(graph, [], { text })).toBe(null);
    const copy = (nodes, edges = []) => JSON.stringify({ flowyard: "steps", origin: HERE, nodes, edges });
    const said = (nodes, edges) => paste(graph, [], { text: copy(nodes, edges) }).problem;
    expect(said([])[0]).toMatch("no step");
    for (const nodes of [[node("a", "set"), node("a", "set")], [{ id: "a" }], [null], [node("a", "set", {}, { position: [0, "1"] })]]) {
      expect(said(nodes)[0]).toMatch("cannot be read");
    }
    // a name every object has is no type of step: it stopped the page, and the draft kept it
    for (const type of ["custom:acme@1.0.0", "constructor", "toString", "__proto__"]) {
      expect(said([node("a", type)])).toEqual(["This Flowyard does not know these steps: {types}", { types: type }]);
    }
    const many = Array.from({ length: 501 }, (_, n) => node(`s${n}`, "set"));
    expect(said(many)).toEqual(["A workflow has at most {steps} steps and {edges} connections.", { steps: 500, edges: 2000 }]);
    expect(said(many.slice(1)) ?? "fits").toBe("fits");
    expect(said([node("a", "set")])[0]).toMatch("at most");  // full now
    expect(graph.past.length).toBe(1);
  });

  test("what does not fit here is left out and counted: outputs, inputs, connections twice, fields nobody knows", () => {
    const graph = createGraph(EMPTY);
    const text = JSON.stringify({ flowyard: "steps", origin: HERE, nodes: [
      node("s", "switch", { cases: [{ id: "1", value: "a" }], gone: "x" }), node("n", "set")],
    edges: [lead("s", "n", "1"), lead("s", "n", "1"), lead("s", "n", "5"), { ...lead("s", "n", "other"), input: "back" },
      { ...lead("s", "n", "other"), disabled: true }] });
    const done = paste(graph, [], { text });
    expect(done.left).toBe(4);
    expect(graph.definition.edges.map((one) => [one.output, one.disabled ?? false])).toEqual([["1", false], ["other", true]]);
    expect("gone" in graph.definition.nodes[0].params).toBe(false);
  });

  test("steps of version 1 come as they are now", () => {
    const graph = createGraph(EMPTY);
    const [id] = paste(graph, [], { text: JSON.stringify({ flowyard: "steps", origin: "", edges: [], nodes: [
      node("w", "switch", { value: "x", cases: "2" })] }) }).ids;
    expect([findNode(graph, id).type_version, findNode(graph, id).params.cases.map((one) => one.id)]).toEqual([3, ["1", "2"]]);
  });
});

describe("steps of another instance", () => {
  const graph = () => createGraph({ ...EMPTY, packages: [{ id: "p", name: "P" }], nodes: [
    node("Call", "httpRequest", { method: "POST" }, { credentials: { auth: 7, gone: 3 } }),
    node("Boss", "approval", { approvers: ["user-2", "group-1"] }), node("Bill", "runWorkflow", { workflow: 17 }),
    node("Pack", "runPackage", { package: "p" }),
    node("Start", "manualTrigger", {}, { settings: { on_failure: { run: "workflow", workflow: 9, set_by: 2 } } })] });
  const ALL = ["Call", "Boss", "Bill", "Pack", "Start"];

  test("come without its credentials, people and workflows, and what runs when they fail", () => {
    const from = graph();
    const into = createGraph(EMPTY);
    const there = paste(from, ALL, { into, origin: "https://other.example.com" }).ids.map((id) => findNode(into, id));
    expect(there.map((one) => one.credentials)).toEqual([{}, {}, {}, {}, {}]);
    expect(there.map((one) => one.params)).toEqual([{ method: "POST" }, { approvers: [] }, { workflow: null }, { package: "" }, {}]);
    expect(there[4].settings).toEqual({});
  });

  test("of this one keep them, but not who chose them, nor a credential the step has no place for", () => {
    const from = graph();
    const here = paste(from, ALL).ids.map((id) => findNode(from, id));
    expect(here[0].credentials).toEqual({ auth: 7 });
    expect(here.slice(1, 4).map((one) => one.params)).toEqual([{ approvers: ["user-2", "group-1"] }, { workflow: 17 }, { package: "p" }]);
    expect(here[4].settings.on_failure).toEqual({ run: "workflow", workflow: 9 });
  });

  test("a start that runs a step which is in neither runs nothing on a failure", () => {
    const from = createGraph({ ...EMPTY, nodes: [node("Oops", "set"),
      node("Start", "manualTrigger", {}, { settings: { on_failure: { run: "step", node: "Oops" } } })] });
    const [here] = paste(from, ["Start"]).ids;
    expect(findNode(from, here).settings.on_failure.node).toBe("Oops");
    const into = createGraph(EMPTY);
    const [there] = paste(from, ["Start"], { into }).ids;
    expect(findNode(into, there).settings).toEqual({});
  });
});

describe("steps as a file and from one (plan 78)", () => {
  test("a file has the chosen steps without their package, and is put in without a credential", () => {
    const graph = createGraph({ ...EMPTY, nodes: [node("a", "manualTrigger"),
      node("b", "httpRequest", {}, { credentials: { auth: 7 }, package: "p" }), node("c", "set")],
    edges: [lead("a", "b"), lead("b", "c")], notes: [{ id: "n1", text: "why", step: "b", side: "top" }] });
    const file = chosenDefinition(graph, ["a", "b"]);
    expect(file).toMatchObject({ engine_version: 1, edges: [lead("a", "b")], settings: {} });
    expect(file.nodes.map((one) => [one.id, "package" in one])).toEqual([["a", false], ["b", false]]);
    expect(chosenDefinition(graph, [])).toBe(null);
    const done = putIn(graph, readSteps(file, TYPES), TYPES, { at: { x: 1000, y: 500 } });
    expect(findNode(graph, done.ids[1]).credentials).toEqual({});
    expect(graph.definition.notes.map((note) => note.step)).toEqual(["b", done.ids[1]]);
  });

  test("a file whose steps have no place says so before anybody asks where they go", () => {
    expect(readSteps({ nodes: [{ id: "a", name: "A", type: "set" }], edges: [] }, TYPES).problem[0]).toMatch("cannot be read");
    expect(readSteps(undefined, TYPES).problem[0]).toMatch("cannot be read");
  });
});

test("a credential is this instance's number only here", () => {
  const graph = createGraph(EMPTY);
  const call = addNode(graph, TYPES.httpRequest, { x: 0, y: 0 });
  setCredential(graph, call.id, "auth", 7);
  rename(graph, call.id, "Call");
  expect(findNode(graph, paste(graph, [call.id]).ids[0]).credentials).toEqual({ auth: 7 });
  expect(findNode(graph, paste(graph, [call.id], { origin: "https://other.example.com" }).ids[0]).credentials).toEqual({});
});
