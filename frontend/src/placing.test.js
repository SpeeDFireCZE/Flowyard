// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { STEP_SIZE } from "./graph.js";
import { NOTE_GAP } from "./canvas/notesLayout.js";
import { ROOM, noteHeight, roomUnder } from "./placing.js";

const step = (id, x, y, more = {}) => ({ id, type: "noOp", name: id, position: [x, y], params: {}, ...more });

describe("where a file's steps go (the owner, 11. 12.: they lay over the workflow's)", () => {
  test("under every step of the workflow, from its left, the box's middle as the paste takes it", () => {
    const there = { nodes: [step("a", 100, 40), step("b", 400, 300)], notes: [] };
    const file = { nodes: [step("x", 0, 0), step("y", 300, 0)], notes: [] };
    const at = roomUnder(there, file);
    const width = 300 + STEP_SIZE.width;
    expect(at).toEqual({ x: 100 + width / 2, y: 300 + STEP_SIZE.height + ROOM + STEP_SIZE.height / 2 });
  });

  test("below the notes under steps and the free notes, measured when the canvas did, and above its own notes", () => {
    const there = { nodes: [step("a", 0, 0)], notes: [{ id: "1", text: "under", step: "a", side: "bottom" },
      { id: "2", text: "free", position: [0, 500] }] };
    const sizes = { "note:1": { width: 220, height: 100 }, "note:2": { width: 220, height: 80 } };
    const file = { nodes: [step("x", 0, 0)], notes: [{ id: "9", text: "From n8n: check it", step: "x", side: "top" }] };
    const at = roomUnder(there, file, { sizeOf: (id) => sizes[id] });
    const top = 500 + 80 + ROOM + noteHeight("From n8n: check it") + NOTE_GAP;
    expect(at.y).toBe(top + STEP_SIZE.height / 2);
  });

  test("a step in a package leaves room for its frame; an empty workflow or file gives none", () => {
    const there = { nodes: [step("a", 0, 0, { package: "p" })], notes: [] };
    const plain = { nodes: [step("a", 0, 0)], notes: [] };
    const file = { nodes: [step("x", 0, 0)], notes: [] };
    expect(roomUnder(there, file).y).toBeGreaterThan(roomUnder(plain, file).y);
    expect(roomUnder({ nodes: [], notes: [] }, file)).toBe(null);
    expect(roomUnder(plain, { nodes: [] })).toBe(null);
  });

  test("a long note is taller than a short one", () => {
    expect(noteHeight("x".repeat(400))).toBeGreaterThan(noteHeight("short"));
    expect(noteHeight("a\nb\nc")).toBeGreaterThan(noteHeight("abc"));
  });
});
