// SPDX-License-Identifier: AGPL-3.0-or-later
// Changes and merge (design of the editor, E6): what differs between the editor's content and a
// version, and that version with copies of the editor's added and changed steps beside it.
import { describe, expect, test } from "vitest";
import { createGraph, replace, undo } from "./graph.js";
import { diff, merge, nothingIn, notTaken } from "./changes.js";

const step = (id, name, type, params = {}, x = 0, y = 0) =>
  ({ id, name, type, type_version: 1, position: [x, y], params, credentials: {}, settings: {} });
const edge = (from, to, output = "main") => ({ from, output, to, input: "main" });
const definition = (nodes, edges = []) => ({ engine_version: 1, nodes, edges, settings: {} });

const THEIRS = definition([step("a", "Manual trigger", "manualTrigger", {}, 0, 0),
  step("b", "HTTP Request", "httpRequest", { url: "https://old.example" }, 300, 0),
  step("c", "IF", "if", {}, 600, 0)], [edge("a", "b")]);
const MINE = definition([step("a", "Manual trigger", "manualTrigger", {}, 40, 90), // moved only
  step("b", "HTTP Request", "httpRequest", { url: "https://new.example" }, 300, 0),
  step("d", "Set fields", "set", { fields: [] }, 300, 200)], [edge("a", "b"), edge("b", "d")]);

describe("diff", () => {
  test("added, removed, changed with the old and the new value; a move is no change", () => {
    const found = diff(MINE, THEIRS);
    expect(found.added.map((node) => node.id)).toEqual(["d"]);
    expect(found.removed.map((node) => node.id)).toEqual(["c"]);
    expect(found.changed).toEqual([{ node: MINE.nodes[1], renamed: null,
      params: [{ name: "url", from: "https://old.example", to: "https://new.example" }], credentials: [], packaged: null, switched: null }]);
    expect(found.edgesAdded).toEqual([edge("b", "d")]);
    expect(found.edgesRemoved).toEqual([]);
  });

  test("a step's credentials chosen, changed or taken away are a change, slot by slot (TODO)", () => {
    const with_ = (credentials) => definition([{ ...step("b", "HTTP Request", "httpRequest"), credentials }]);
    expect(diff(with_({ auth: 7 }), with_({ auth: 5 })).changed[0].credentials).toEqual([{ slot: "auth", from: 5, to: 7 }]);
    expect(diff(with_({ auth: 7 }), with_({})).changed[0].credentials).toEqual([{ slot: "auth", from: null, to: 7 }]);
    expect(diff(with_({}), with_({ auth: 5 })).changed[0].credentials).toEqual([{ slot: "auth", from: 5, to: null }]);
    expect(diff(with_({ auth: 5 }), with_({ auth: 5 })).changed).toEqual([]);
    expect(diff(with_({ auth: null }), with_({})).changed).toEqual([]); // none either way
  });

  test("a step turned off or on says so (review of 4. 12., M3)", () => {
    const with_ = (settings) => definition([{ ...step("b", "HTTP Request", "httpRequest"), settings }]);
    expect(diff(with_({ disabled: true }), with_({})).changed[0].switched).toBe("off");
    expect(diff(with_({}), with_({ disabled: true })).changed[0].switched).toBe("on");
    expect(diff(with_({}), with_({})).changed).toEqual([]);
  });

  test("the same content has no changes", () => {
    const found = diff(THEIRS, JSON.parse(JSON.stringify(THEIRS)));
    expect([found.added, found.removed, found.changed, found.edgesAdded, found.edgesRemoved].every((list) => !list.length))
      .toBe(true);
  });
});

describe("merge", () => {
  test("their version stays, copies of mine stand beside it with their connections", () => {
    const merged = merge(THEIRS, MINE, diff(MINE, THEIRS), " (yours)");
    expect(merged.nodes.slice(0, 3)).toEqual(THEIRS.nodes);
    const copies = merged.nodes.slice(3);
    expect(copies.map((node) => node.name).sort()).toEqual(["HTTP Request (yours)", "Set fields"]);
    const right = Math.max(...THEIRS.nodes.map((node) => node.position[0]));
    expect(copies.every((node) => node.position[0] > right)).toBe(true);
    expect(new Set(copies.map((node) => node.id)).size).toBe(2);
    expect(copies.some((node) => ["b", "d"].includes(node.id))).toBe(false); // new ids
    const byName = Object.fromEntries(copies.map((node) => [node.name, node.id]));
    expect(merged.edges).toEqual([...THEIRS.edges, edge(byName["HTTP Request (yours)"], byName["Set fields"])]);
    // the copies keep their layout: Set fields 200 below the HTTP Request
    const call = copies.find((node) => node.name === "HTTP Request (yours)");
    const set = copies.find((node) => node.name === "Set fields");
    expect(set.position[1] - call.position[1]).toBe(200);
    expect(merged.nodes.find((node) => node.id === "c")).toBeTruthy(); // my removal is not copied
  });

  test("a merge is one step of undo", () => {
    const graph = createGraph(MINE);
    replace(graph, merge(THEIRS, MINE, diff(MINE, THEIRS), " (yours)"));
    undo(graph);
    expect(graph.definition).toEqual(MINE);
  });
});

describe("merge after a conflict (review of plan 09, I4)", () => {
  test("only my changes since the version I started from are copied, not the colleague's", () => {
    const base = definition([step("a", "Manual trigger", "manualTrigger"), step("b", "HTTP Request", "httpRequest",
      { url: "https://x" }, 300)], [edge("a", "b")]);
    const theirs = definition([step("a", "Manual trigger", "manualTrigger")]); // the colleague removed b
    const mine = definition([...base.nodes, step("c", "Set fields", "set", { fields: [] }, 300, 200)],
      [...base.edges]); // I added c
    const merged = merge(theirs, mine, diff(mine, base), " (yours)");
    expect(merged.nodes.map((node) => node.name)).toEqual(["Manual trigger", "Set fields"]);
  });
});

describe("connections turned off and on (design of the editor, E7)", () => {
  test("a connection in both with another state is counted, not added or removed", () => {
    const on = definition(THEIRS.nodes, [edge("a", "b")]);
    const off = definition(THEIRS.nodes, [{ ...edge("a", "b"), disabled: true }]);
    const found = diff(off, on);
    expect(found.edgesOff).toHaveLength(1);
    expect(found.edgesOn).toHaveLength(0);
    expect(found.edgesAdded).toEqual([]);
    expect(found.edgesRemoved).toEqual([]);
    expect(diff(on, off).edgesOn).toHaveLength(1);
    expect(diff(on, { ...on, edges: [{ ...edge("a", "b"), disabled: false }] }).edgesOff).toHaveLength(0);
  });
});

describe("the Action on failure in Changes and Merge (review of plan 17, minors 1 and 2)", () => {
  const start = (action) => ({ ...step("a", "Start", "manualTrigger"), settings: action ? { on_failure: action } : {} });
  test("who chose a workflow, which the server adds, is no change", () => {
    const saved = definition([start({ run: "workflow", workflow: 7, set_by: 3 })]);
    const editor = definition([start({ run: "workflow", workflow: 7 })]);
    expect(diff(editor, saved).changed).toEqual([]);
    expect(diff(definition([start({ run: "workflow", workflow: 8 })]), saved).changed.map((c) => c.node.id)).toEqual(["a"]);
  });
  test("a copied start step runs the copy of a copied step On error", () => {
    const theirs = definition([step("x", "Other", "set")]);
    const mine = definition([start({ run: "step", node: "e" }), step("e", "Oops", "errorTrigger", {}, 0, 200)]);
    const merged = merge(theirs, mine, diff(mine, theirs), " (mine)");
    const copied = merged.nodes.filter((node) => node.id !== "x");
    const oops = copied.find((node) => node.type === "errorTrigger");
    expect(copied.find((node) => node.type === "manualTrigger").settings.on_failure).toEqual({ run: "step", node: oops.id });
    expect(oops.id).not.toBe("e");
  });
});

describe("packages in Changes and merge (review of plan 38)", () => {
  const base = () => ({ nodes: [{ id: "a", name: "A", type: "set", position: [0, 0], params: {}, settings: {} }],
    edges: [] });

  test("a step that joined a package and a package renamed are changes", () => {
    const theirs = { ...base(), packages: [{ id: "p", name: "Old", folded: false }] };
    const mine = { nodes: [{ ...base().nodes[0], package: "p" }], edges: [],
      packages: [{ id: "p", name: "New", folded: true }] };
    const found = diff(mine, theirs);
    expect(found.changed.map((change) => change.packaged)).toEqual([{ from: null, to: "p" }]);
    expect(found.packages).toEqual([{ id: "p", name: "New", change: "renamed", from: "Old" }]);
  });

  test("a merge never brings a package's ends or its membership into a version without the package", () => {
    const theirs = base();
    const mine = { nodes: [...base().nodes,
      { id: "i", name: "In", type: "packageInput", package: "p", position: [0, 100], params: {}, settings: {} },
      { id: "r", name: "Call", type: "runPackage", position: [0, 200], params: { package: "p" }, settings: {} },
      { id: "s", name: "Inside", type: "set", package: "p", position: [100, 100], params: {}, settings: {} }],
    edges: [], packages: [{ id: "p", name: "P", folded: false }] };
    const merged = merge(theirs, mine, diff(mine, theirs), " (mine)");
    expect(merged.nodes.some((node) => node.type === "packageInput")).toBe(false);
    expect(merged.nodes.every((node) => !node.package)).toBe(true);
    expect(merged.nodes.find((node) => node.name === "Call").params.package).toBe("");
  });
});

describe("notes in Changes and a merge (plan 62)", () => {
  const withNotes = (nodes, notes) => ({ ...definition(nodes), notes });
  const base = [step("a", "Start", "manualTrigger"), step("b", "Call", "httpRequest", {}, 300)];

  test("notes added, changed (text or place) and removed are told apart", () => {
    const theirs = withNotes(base, [{ id: "n1", text: "same", position: [0, 0] }, { id: "n2", text: "old", step: "b", side: "top" },
      { id: "n3", text: "moved", position: [0, 0] }, { id: "n4", text: "gone", position: [0, 0] }]);
    const mine = withNotes(base, [{ id: "n1", text: "same", position: [0, 0] }, { id: "n2", text: "new", step: "b", side: "top" },
      { id: "n3", text: "moved", position: [5, 5] }, { id: "n5", text: "fresh", step: "a", side: "left" }]);
    const found = diff(mine, theirs);
    expect(found.notesAdded.map((one) => one.id)).toEqual(["n5"]);
    expect(found.notesChanged.map((one) => one.id)).toEqual(["n2", "n3"]);
    expect(found.notesRemoved.map((one) => one.id)).toEqual(["n4"]);
    const none = diff(definition(base), definition(base));
    expect([none.notesAdded, none.notesChanged, none.notesRemoved]).toEqual([[], [], []]);
  });

  test("a merge brings my added and changed notes, stuck to the copies of my steps", () => {
    const theirs = withNotes(base, []);
    const mine = withNotes([...base, step("d", "Set fields", "set", {}, 300, 200)],
      [{ id: "n1", text: "on my new step", step: "d", side: "right" }, { id: "n2", text: "free", position: [1, 2] },
        { id: "n3", text: "on a step of theirs", step: "a", side: "top" }]);
    const merged = merge(theirs, mine, diff(mine, theirs), " (yours)");
    const copy = merged.nodes.find((node) => node.name === "Set fields");
    expect(merged.notes.map((one) => [one.text, one.step ?? null])).toEqual([["on my new step", copy.id],
      ["free", null], ["on a step of theirs", "a"]]);
    expect(new Set(merged.notes.map((one) => one.id)).size).toBe(3);
  });
});

describe("what a merge does not take over (audit of 24. 12. 2026, area A12)", () => {
  const base = { ...definition([step("a", "Start", "manualTrigger"), step("b", "Call", "httpRequest", {}, 300),
    step("c", "Mail", "sendEmail", {}, 600), step("x", "Old", "set", {}, 900)],
  [edge("a", "b"), edge("b", "c"), edge("c", "x")]), packages: [{ id: "p", name: "Billing" }],
  notes: [{ id: "n1", text: "gone", position: [0, 0] }] };
  const mine = { ...definition([...base.nodes.slice(0, 2), { ...base.nodes[2], params: { to: "x" } }, step("d", "Log", "set"),
    step("e", "End", "set")], [{ ...edge("a", "b"), disabled: true }, edge("a", "c"), edge("c", "d"), edge("d", "e"), edge("b", "d")]),
  packages: [{ id: "p", name: "Invoices" }], notes: [{ id: "n2", text: "on b", step: "b", side: "top" }] };
  const theirs = definition([base.nodes[0], base.nodes[2], base.nodes[3]], [edge("c", "x")]);  // b removed by the colleague

  test("is told by name: steps, connections that lead to an uncopied step, packages and notes", () => {
    const found = diff(mine, base);
    const left = notTaken(found, mine, theirs);
    const ways = (edges) => edges.map((one) => `${one.from} → ${one.to}`);
    expect(left.removed.map((node) => node.name)).toEqual(["Old"]);
    expect(ways(left.edgesAdded)).toEqual(["Start → Mail", "Call → Log"]);  // Mail → Log → End came with the copies
    expect(ways(left.edgesRemoved)).toEqual(["Call → Mail"]);  // Mail → Old went with the step
    expect([ways(left.edgesOff), left.edgesOn]).toEqual([["Start → Call"], []]);
    expect(left.packages).toEqual([{ id: "p", name: "Invoices", change: "renamed", from: "Billing" }]);
    expect([left.notesRemoved.length, left.notesLost.map((note) => note.text)]).toEqual([1, ["on b"]]);
  });

  test("nothing is left when all of it came over, and nothing is found where only places differ", () => {
    const added = definition([...base.nodes, step("d", "Log", "set"), step("e", "End", "set")], [...base.edges, edge("d", "e")]);
    const left = notTaken(diff(added, definition(base.nodes, base.edges)), added, base);
    expect(Object.values(left).every((list) => !list.length)).toBe(true);
    const moved = definition(base.nodes.map((node) => ({ ...node, position: [9, 9] })), base.edges);
    expect([nothingIn(diff(moved, definition(base.nodes, base.edges))), nothingIn(diff(mine, base))]).toEqual([true, false]);
  });

  test("a copy reads the copy of the step it names, and its name fits with the ending", () => {
    const long = "é".repeat(100);
    const old = definition([step("o", long, "set", { fields: [] })]);
    const changed = definition([step("o", long, "set", { fields: [{ name: "x", value: "1" }] }),
      step("r", "Reads", "set", { fields: [{ name: "y", value: `{{ steps["${long}"][0].x }}` }] })]);
    const [reads, copy] = merge(old, changed, diff(changed, old), " (yours)").nodes.slice(1);
    expect(copy.name).toBe(`${"é".repeat(92)} (yours)`);
    expect(reads.params.fields[0].value).toBe(`{{ steps["${copy.name}"][0].x }}`);
  });
});

describe("review of plan 62", () => {
  test("a note in another key order is no change (M7)", () => {
    const one = { ...definition([]), notes: [{ id: "n1", text: "x", step: "a", side: "top" }] };
    const other = { ...definition([]), notes: [{ id: "n1", step: "a", side: "top", text: "x" }] };
    expect(diff(one, other).notesChanged).toEqual([]);
  });
});
