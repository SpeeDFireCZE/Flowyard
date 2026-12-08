// SPDX-License-Identifier: AGPL-3.0-or-later
// Sticky notes of a workflow (plan 62; the owner, 8. 12.): its content, changed with Undo as steps are. A note is
// {id, text} and either stuck to a step's side ({step, side}) or free at a place ({position: [x, y]}). Removing a step
// removes its notes and a copy of steps carries them (graph.js); the server checks their shape (engine/notes.py).
import { MAX_NOTES, freeNoteId, record } from "./graph.js";

export function notesOf(graph) {
  return graph.definition.notes || [];
}

export function stuckTo(graph, stepId) {
  return notesOf(graph).filter((note) => note.step === stepId);
}

export function findNote(graph, id) {
  return notesOf(graph).find((note) => note.id === id) || null;
}

// The place part of a note: stuck ({step, side}) or free ({position}), never both.
function placeOf({ step, side, position }) {
  return step ? { step, side } : { position: [Number(position[0]), Number(position[1])] };
}

// The new note's id; null when the workflow has as many as the server keeps (review of plan 62).
export function addNote(graph, { text, step = null, side = null, position = null }) {
  if (notesOf(graph).length >= MAX_NOTES) return null;
  record(graph);
  const id = freeNoteId(graph.definition);
  graph.definition.notes = [...notesOf(graph), { id, text, ...placeOf({ step, side, position }) }];
  return id;
}

// `changes`: {text?} and a place ({step, side} or {position}); the same values record nothing.
export function updateNote(graph, id, changes) {
  const note = findNote(graph, id);
  if (!note) return false;
  const place = changes.step || changes.position ? placeOf(changes) : placeOf(note);
  const next = { id, text: changes.text ?? note.text, ...place };
  if (sameNote(next, note)) return false;
  record(graph);
  graph.definition.notes = notesOf(graph).map((one) => (one.id === id ? next : one));
  return true;
}

export function removeNote(graph, id) {
  if (!findNote(graph, id)) return false;
  record(graph);
  graph.definition.notes = notesOf(graph).filter((note) => note.id !== id);
  return true;
}

// A free note dragged on the canvas; a stuck one moves with its step only.
export function moveNote(graph, id, position) {
  const note = findNote(graph, id);
  if (!note || note.step) return false;
  return updateNote(graph, id, { position });
}

// The same note, whatever order its keys come in (a file's notes have the server's; review of plan 62).
export function sameNote(one, other) {
  const fields = (note) => JSON.stringify(["id", "text", "step", "side", "position"].map((key) => note[key] ?? null));
  return fields(one) === fields(other);
}
