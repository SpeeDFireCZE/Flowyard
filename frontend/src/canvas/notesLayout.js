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
