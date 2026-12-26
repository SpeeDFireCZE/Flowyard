// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 62: a note stuck to a step's side is drawn against that side, a gap away.
import { expect, test } from "vitest";
import { STEP_SIZE } from "../graph.js";
import { NOTE_GAP, notePlace, stuckNotePlaces } from "./notesLayout.js";

const STEP = { x: 100, y: 200, width: 220, height: 72 };
const NOTE = { width: 220, height: 90 };

test("each side's place", () => {
  expect(notePlace("right", STEP, NOTE)).toEqual({ x: 100 + 220 + NOTE_GAP, y: 200 });
  expect(notePlace("left", STEP, NOTE)).toEqual({ x: 100 - 220 - NOTE_GAP, y: 200 });
  expect(notePlace("bottom", STEP, NOTE)).toEqual({ x: 100, y: 200 + 72 + NOTE_GAP });
  expect(notePlace("top", STEP, NOTE)).toEqual({ x: 100, y: 200 - 90 - NOTE_GAP });
});

test("a long note on the top grows upward and never covers its step (Review Focus 2)", () => {
  const tall = { width: 220, height: 400 };
  const place = notePlace("top", STEP, tall);
  expect(place.y + tall.height).toBe(STEP.y - NOTE_GAP);
});

test("the place follows the step's box as it is now (Review Focus 1)", () => {
  const moved = { ...STEP, x: 500, y: 40, width: 300 };
  expect(notePlace("right", moved, NOTE)).toEqual({ x: 500 + 300 + NOTE_GAP, y: 40 });
});

test("the stuck notes of steps that moved, placed against where the steps are now (the owner, 8. 12.)", () => {
  const notes = [{ id: "n1", step: "a", side: "right" }, { id: "n2", step: "b", side: "top" },
    { id: "n3", position: [5, 5] }];
  const sizes = { a: { width: 200, height: 80 }, "note:n1": { width: 220, height: 40 } };
  const at = new Map([["a", { x: 100, y: 50 }]]);
  expect(stuckNotePlaces(notes, at, (id) => sizes[id])).toEqual(new Map([["note:n1", { x: 312, y: 50 }]]));
});

test("a note not measured yet, or a step not measured, takes the sizes it is drawn with first", () => {
  const at = new Map([["a", { x: 0, y: 0 }]]);
  expect(stuckNotePlaces([{ id: "n1", step: "a", side: "bottom" }], at, () => undefined))
    .toEqual(new Map([["note:n1", { x: 0, y: STEP_SIZE.height + NOTE_GAP }]]));
});
