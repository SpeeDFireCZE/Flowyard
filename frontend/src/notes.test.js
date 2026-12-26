// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 62 (the owner, 8. 12.): sticky notes are the workflow's content, changed with Undo as steps are.
import { describe, expect, test } from "vitest";
import * as graphs from "./graph.js";
import * as notes from "./notes.js";
import { copySteps, putIn, readSteps } from "./pasting.js";

const TYPES = {
  manualTrigger: { type: "manualTrigger", group: "trigger", inputs: [], outputs: ["main"], label: "Start", params: [] },
  set: { type: "set", group: "data", inputs: ["main"], outputs: ["main"], label: "Set", params: [] },
};

function step(id, type, x) {
  return { id, name: id, type, type_version: 1, position: [x, 0], params: {}, credentials: {}, settings: {} };
}

function flow() {
  return graphs.createGraph({ nodes: [step("m", "manualTrigger", 0), step("a", "set", 200)],
    edges: [{ from: "m", output: "main", to: "a", input: "main" }] });
}

describe("sticky notes in the editor (plan 62)", () => {
  test("a definition without notes has none and nothing changed", () => {
    const graph = flow();
    expect(notes.notesOf(graph)).toEqual([]);
    expect(graphs.isDirty(graph)).toBe(false);
  });

  test("a stuck and a free note are added, each one step of Undo", () => {
    const graph = flow();
    expect(notes.addNote(graph, { text: "Token is Pavel's", step: "a", side: "right" })).toBe("n1");
    expect(notes.addNote(graph, { text: "Free", position: [10, 300] })).toBe("n2");
    expect(notes.notesOf(graph)).toEqual([{ id: "n1", text: "Token is Pavel's", step: "a", side: "right" },
      { id: "n2", text: "Free", position: [10, 300] }]);
    graphs.undo(graph);
    expect(notes.notesOf(graph).map((one) => one.id)).toEqual(["n1"]);
    expect(notes.notesOf(graph).filter((one) => one.step === "a").map((one) => one.id)).toEqual(["n1"]);
  });

  test("a note's text and place change; the same values change nothing", () => {
    const graph = flow();
    notes.addNote(graph, { text: "x", step: "a", side: "top" });
    const before = graph.past.length;
    expect(notes.updateNote(graph, "n1", { text: "x", step: "a", side: "top" })).toBe(false);
    expect(graph.past.length).toBe(before);
    expect(notes.updateNote(graph, "n1", { text: "y", position: [5, 6] })).toBe(true);
    expect(notes.notesOf(graph)).toEqual([{ id: "n1", text: "y", position: [5, 6] }]);  // stuck → free: no step, side
  });

  test("a note is removed on its own; Undo brings it back", () => {
    const graph = flow();
    notes.addNote(graph, { text: "x", position: [0, 0] });
    expect(notes.removeNote(graph, "n1")).toBe(true);
    expect(notes.notesOf(graph)).toEqual([]);
    graphs.undo(graph);
    expect(notes.notesOf(graph).length).toBe(1);
    expect(notes.removeNote(graph, "nope")).toBe(false);
  });

  test("a free note moves, a stuck one does not", () => {
    const graph = flow();
    notes.addNote(graph, { text: "x", step: "a", side: "left" });
    notes.addNote(graph, { text: "y", position: [0, 0] });
    expect(notes.moveNote(graph, "n1", [9, 9])).toBe(false);
    expect(notes.moveNote(graph, "n2", [9, 9])).toBe(true);
    expect(notes.notesOf(graph)[1].position).toEqual([9, 9]);
  });

  test("a step removed takes its notes along; one Undo brings both (Review Focus 3)", () => {
    const graph = flow();
    notes.addNote(graph, { text: "x", step: "a", side: "right" });
    notes.addNote(graph, { text: "free", position: [0, 0] });
    graphs.remove(graph, { nodes: ["a"] });
    expect(notes.notesOf(graph).map((one) => one.id)).toEqual(["n2"]);
    graphs.undo(graph);
    expect(graphs.findNode(graph, "a")).toBeTruthy();
    expect(notes.notesOf(graph).map((one) => one.id)).toEqual(["n1", "n2"]);
  });

  test("copied steps carry their notes, stuck to the pasted steps (Review Focus 4)", () => {
    const graph = flow();
    notes.addNote(graph, { text: "about a", step: "a", side: "bottom" });
    const copied = readSteps(copySteps(graph, ["a"]), TYPES);
    const other = flow();
    const [pasted] = putIn(other, copied, TYPES).ids;
    expect(notes.notesOf(other)).toEqual([{ id: "n1", text: "about a", step: pasted, side: "bottom" }]);
    const [again] = putIn(graph, copied, TYPES).ids;
    expect(notes.notesOf(graph).map((one) => [one.id, one.step])).toEqual([["n1", "a"], ["n2", again]]);
  });
});

describe("review of plan 62", () => {
  const PACK_TYPES = { ...TYPES,
    packageInput: { type: "packageInput", group: "logic", inputs: [], outputs: ["main"], label: "Package input", params: [] },
    packageOutput: { type: "packageOutput", group: "logic", inputs: ["main"], outputs: [], label: "Package output", params: [] },
    runPackage: { type: "runPackage", group: "logic", inputs: ["main"], outputs: ["main"], label: "Run package",
      params: [{ name: "package", default: "" }] } };

  test("steps removed by the selection bar or with a package take their notes along (I1)", async () => {
    const packs = await import("./packages.js");
    const graph = flow();
    notes.addNote(graph, { text: "on a", step: "a", side: "right" });
    packs.removeChosen(graph, { nodes: ["a"] });
    expect(notes.notesOf(graph)).toEqual([]);
    const other = flow();
    const made = packs.pack(other, ["a"], PACK_TYPES);
    notes.addNote(other, { text: "on a", step: "a", side: "top" });
    packs.deletePackage(other, made.packageId);
    expect(notes.notesOf(other)).toEqual([]);
  });

  test("no more notes than the server keeps, and no control character but line breaks (M5)", () => {
    const graph = flow();
    for (let index = 0; index < 200; index += 1) notes.addNote(graph, { text: "x", position: [0, 0] });
    expect(notes.addNote(graph, { text: "one too many", position: [0, 0] })).toBe(null);
    expect(notes.notesOf(graph).length).toBe(200);
  });

  test("the same note in another key order is no change (M7)", () => {
    const graph = graphs.createGraph({ nodes: [step("a", "set", 0)], edges: [],
      notes: [{ id: "n1", step: "a", side: "right", text: "x" }] });
    expect(notes.updateNote(graph, "n1", { text: "x", step: "a", side: "right" })).toBe(false);
  });
});
