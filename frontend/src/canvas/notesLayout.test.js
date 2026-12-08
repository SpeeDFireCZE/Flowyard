// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 62: a note stuck to a step's side is drawn against that side, a gap away.
import { expect, test } from "vitest";
import { NOTE_GAP, notePlace } from "./notesLayout.js";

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
