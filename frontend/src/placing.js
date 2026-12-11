// SPDX-License-Identifier: AGPL-3.0-or-later
// Where the steps of a file go (plan 80; the owner, 11. 12.: imported steps lay over the workflow's, "vyhraď jim místo
// jako pro balíčky"): under everything the workflow shows - its steps with their packages' frames, the notes under
// its steps, its free notes - from its left, with room above them for their own notes on top, as Tidy up puts the
// packages under the flow. Gives the middle of their box, the place graph.pasteSteps centres them on.
import { PACKAGE_ENDS, STEP_SIZE, stepHeight } from "./graph.js";
import { NOTE_GAP, NOTE_HEIGHT, NOTE_ID } from "./canvas/notesLayout.js";
import { PAD } from "./packages.js";

export const ROOM = 80;  // between what the workflow shows and the steps put in
const LINE = 18;  // a note's line, about
const CHARS = 30;  // a note's characters on a line, about
const EDGES = 24;  // a note's padding

// A note's height before the canvas measured it: its lines, a long one wrapped.
export function noteHeight(text) {
  const lines = String(text || "").split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / CHARS)), 0);
  return Math.max(NOTE_HEIGHT, EDGES + LINE * lines);
}

// `sizeOf(id)`: a box as the canvas measured it (a step's id, NOTE_ID + a note's id), if it did; null when the workflow
// or the file has no step (the place is the paste's own then).
export function roomUnder(definition, file, { types = {}, sizeOf = () => null } = {}) {
  const steps = definition?.nodes || [];
  const coming = (file?.nodes || []).filter((node) => !PACKAGE_ENDS.includes(node.type));
  if (!steps.length || !coming.length) return null;
  const byId = new Map(steps.map((node) => [node.id, node]));
  const heightOf = (node) => sizeOf(node.id)?.height ?? stepHeight(node, types[node.type]);
  const noteOf = (note) => sizeOf(`${NOTE_ID}${note.id}`)?.height ?? noteHeight(note.text);
  let bottom = Math.max(...steps.map((node) => node.position[1] + heightOf(node) + (node.package ? PAD : 0)));
  for (const note of definition.notes || []) {
    if (Array.isArray(note.position)) bottom = Math.max(bottom, note.position[1] + noteOf(note));
    const under = note.side === "bottom" && byId.get(note.step);
    if (under) bottom = Math.max(bottom, under.position[1] + heightOf(under) + NOTE_GAP + noteOf(note));
  }
  const above = Math.max(0, ...(file.notes || []).filter((note) => note.side === "top")
    .map((note) => noteHeight(note.text) + NOTE_GAP));
  const xs = coming.map((node) => node.position[0]);
  const ys = coming.map((node) => node.position[1]);
  const width = Math.max(...xs) - Math.min(...xs) + STEP_SIZE.width;
  const height = Math.max(...ys) - Math.min(...ys) + STEP_SIZE.height;
  const left = Math.min(...steps.map((node) => node.position[0]));
  return { x: left + width / 2, y: bottom + ROOM + above + height / 2 };
}
