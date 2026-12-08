// SPDX-License-Identifier: AGPL-3.0-or-later
// The owner, 7. 12.: a save asks for the version's name and notes; the notes start as what changed against the
// version in that environment.
import { describe, expect, test } from "vitest";
import { notesOf } from "./versionNotes.js";

const node = (id, name, params = {}) => ({ id, name, type: "set", type_version: 1, position: [0, 0], params,
  credentials: {}, settings: {} });
const edge = (from, to) => ({ from, output: "main", to, input: "main" });
const words = (text, values = {}) => text.replace(/\{(\w+)\}/g, (_all, key) => values[key]);

describe("a version's notes (the owner, 7. 12.)", () => {
  test("what changed, by kind, one line each", () => {
    const theirs = { nodes: [node("a", "Start"), node("b", "Fetch", { url: "x" }), node("c", "Old")], edges: [edge("a", "b")] };
    const mine = { nodes: [node("a", "Start"), node("b", "Fetch", { url: "y" }), node("d", "Mail")],
      edges: [edge("a", "b"), edge("b", "d")] };
    expect(notesOf(mine, theirs, words)).toBe("Added: Mail\\nChanged: Fetch\\nRemoved: Old\\nConnections: 1 added".replace(/\\n/g, "\n"));
  });

  test("the first version, and nothing changed", () => {
    expect(notesOf({ nodes: [node("a", "Start")], edges: [] }, null, words)).toBe("Added: Start");
    const same = { nodes: [node("a", "Start")], edges: [] };
    expect(notesOf(same, same, words)).toBe("");
  });

  test("none when the version there could not be read, not every step added (review of 7. 12.)", () => {
    expect(notesOf({ nodes: [node("a", "Webhook")], edges: [] }, undefined, words)).toBe("");
  });
});

describe("a version's notes tell the sticky notes (plan 62)", () => {
  test("added, changed and removed notes in one line; none, no line", () => {
    const theirs = { nodes: [], edges: [], notes: [{ id: "n1", text: "a", position: [0, 0] }, { id: "n2", text: "b", position: [0, 0] },
      { id: "n3", text: "c", position: [0, 0] }, { id: "n4", text: "d", position: [0, 0] }] };
    const mine = { nodes: [], edges: [], notes: [{ id: "n1", text: "A", position: [0, 0] }, { id: "n2", text: "b", position: [9, 0] },
      { id: "n3", text: "c", position: [0, 0] }, { id: "n5", text: "e", position: [0, 0] }] };
    expect(notesOf(mine, theirs, words)).toBe("Notes: 1 added, 2 changed, 1 removed");
    expect(notesOf({ nodes: [], edges: [] }, { nodes: [], edges: [] }, words)).toBe("");
  });
});
