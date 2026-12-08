// SPDX-License-Identifier: AGPL-3.0-or-later
// Where a sticky note stuck to a step is drawn (plan 62): against the side it is stuck to, NOTE_GAP away; on the top
// its bottom edge is the gap above the step, so a long note grows upward and never covers its step.
export const NOTE_GAP = 12;
export const NOTE_WIDTH = 220;
export const NOTE_HEIGHT = 60;  // before the canvas measures it

// `step` and `note`: their boxes as drawn ({x, y, width, height} and {width, height}).
export function notePlace(side, step, note) {
  if (side === "top") return { x: step.x, y: step.y - note.height - NOTE_GAP };
  if (side === "bottom") return { x: step.x, y: step.y + step.height + NOTE_GAP };
  if (side === "left") return { x: step.x - note.width - NOTE_GAP, y: step.y };
  return { x: step.x + step.width + NOTE_GAP, y: step.y };
}

export const NOTE_ID = "note:";  // a sticky note's id on the canvas: NOTE_ID + its id

// The places of the notes stuck to the steps of `at` (a step's id → {x, y}, where it is now: while it is dragged, the
// owner, 8. 12.: a stuck note jumped once its step was let go), by the note's id on the canvas. `sizeOf(id)`: a box as
// measured, if it is; `stepSize`: a step's before it is measured.
export function stuckNotePlaces(notes, at, sizeOf, stepSize) {
  const placed = new Map();
  for (const note of notes) {
    const step = note.step && at.get(note.step);
    if (!step) continue;
    const id = `${NOTE_ID}${note.id}`;
    const box = { ...step, ...(sizeOf(note.step) || stepSize) };
    placed.set(id, notePlace(note.side, box, sizeOf(id) || { width: NOTE_WIDTH, height: NOTE_HEIGHT }));
  }
  return placed;
}
