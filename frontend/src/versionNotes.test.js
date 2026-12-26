// SPDX-License-Identifier: AGPL-3.0-or-later
// The owner, 7. 12.: a save asks for the version's name and notes; the notes start as what changed against the
// version in that environment.
import { describe, expect, test } from "vitest";
import { MAX_NOTE, notesOf } from "./versionNotes.js";

const node = (id, name, params = {}) => ({ id, name, type: "set", type_version: 1, position: [0, 0], params,
  credentials: {}, settings: {} });
const edge = (from, to) => ({ from, output: "main", to, input: "main" });

describe("a version's notes (the owner, 7. 12.)", () => {
  test("what changed, by kind, one line each", () => {
    const theirs = { nodes: [node("a", "Start"), node("b", "Fetch", { url: "x" }), node("c", "Old")], edges: [edge("a", "b")] };
    const mine = { nodes: [node("a", "Start"), node("b", "Fetch", { url: "y" }), node("d", "Mail")],
      edges: [edge("a", "b"), edge("b", "d")] };
    expect(notesOf(mine, theirs)).toBe("Added: Mail\\nChanged: Fetch\\nRemoved: Old\\nConnections: 1 added".replace(/\\n/g, "\n"));
  });

  test("the first version, and nothing changed", () => {
    expect(notesOf({ nodes: [node("a", "Start")], edges: [] }, null)).toBe("Added: Start");
    const same = { nodes: [node("a", "Start")], edges: [] };
    expect(notesOf(same, same)).toBe("");
  });

  test("none when the version there could not be read, not every step added (review of 7. 12.)", () => {
    expect(notesOf({ nodes: [node("a", "Webhook")], edges: [] }, undefined)).toBe("");
  });
});

describe("a version's notes tell the sticky notes (plan 62)", () => {
  test("added, changed and removed notes in one line; none, no line", () => {
    const theirs = { nodes: [], edges: [], notes: [{ id: "n1", text: "a", position: [0, 0] }, { id: "n2", text: "b", position: [0, 0] },
      { id: "n3", text: "c", position: [0, 0] }, { id: "n4", text: "d", position: [0, 0] }] };
    const mine = { nodes: [], edges: [], notes: [{ id: "n1", text: "A", position: [0, 0] }, { id: "n2", text: "b", position: [9, 0] },
      { id: "n3", text: "c", position: [0, 0] }, { id: "n5", text: "e", position: [0, 0] }] };
    expect(notesOf(mine, theirs)).toBe("Notes: 1 added, 2 changed, 1 removed");
    expect(notesOf({ nodes: [], edges: [] }, { nodes: [], edges: [] })).toBe("");
  });
});

describe("a version's notes fit where the server keeps them (audit of 24. 12. 2026, area A12)", () => {
  test("many steps are told by the first of them and how many more", () => {
    const many = (count, at = 0) => Array.from({ length: count }, (_, n) => node(`s${at}-${n}`, `Load customer ${n} from the CRM`));
    const note = notesOf({ nodes: many(120), edges: [] }, null);
    expect(note).toMatch(/^Added: Load customer 0 from the CRM, .* and \d+ more$/);
    expect(note.split(", ").length + Number(/and (\d+) more$/.exec(note)[1])).toBe(120);
    const changed = many(120, 1);
    const all = notesOf({ nodes: [...many(250), ...changed.map((one) => ({ ...one, params: { x: 1 } }))], edges: [] },
      { nodes: [...changed, ...many(130, 2)], edges: [] });
    expect([all.split("\n").length, all.length < MAX_NOTE]).toEqual([3, true]);
    const wide = Array.from({ length: 30 }, (_, n) => node(`w${n}`, `${"ř".repeat(97)}${n}`));
    expect(notesOf({ nodes: wide, edges: [] }, null).length).toBeLessThan(MAX_NOTE);
  });

  test("packages added, renamed and removed are told", () => {
    const with_ = (...packages) => ({ nodes: [], edges: [], packages });
    expect(notesOf(with_({ id: "a", name: "New" }, { id: "b", name: "Mail" }), with_({ id: "a", name: "Old" }, { id: "c", name: "X" })))
      .toBe("Packages: 1 added, 1 changed, 1 removed");
  });
});
