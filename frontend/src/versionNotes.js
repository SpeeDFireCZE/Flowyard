// SPDX-License-Identifier: AGPL-3.0-or-later
// A version's notes as a save offers them (the owner, 7. 12.: the name and notes of a version, asked at its save):
// what the editor's content changed against the version in that environment (none yet: every step is added), one
// line for each kind, in the reader's words (`words(text, values)`: t). `theirs` undefined: that version could not be
// read, so no notes rather than every step "Added" (review of 7. 12.).
import { diff } from "./changes.js";

export function notesOf(mine, theirs, words) {
  if (theirs === undefined) return "";
  const found = diff(mine, theirs || { nodes: [], edges: [] });
  const names = (nodes) => nodes.map((node) => node.name).join(", ");
  const lines = [];
  if (found.added.length) lines.push(words("Added: {names}", { names: names(found.added) }));
  if (found.changed.length) lines.push(words("Changed: {names}", { names: names(found.changed.map((one) => one.node || one)) }));
  if (found.removed.length) lines.push(words("Removed: {names}", { names: names(found.removed) }));
  const connections = [];
  if (found.edgesAdded.length) connections.push(words("{count} added", { count: found.edgesAdded.length }));
  if (found.edgesRemoved.length) connections.push(words("{count} removed", { count: found.edgesRemoved.length }));
  const switched = found.edgesOff.length + found.edgesOn.length;
  if (switched) connections.push(words("{count} turned off or on", { count: switched }));
  if (theirs && connections.length) lines.push(words("Connections: {list}", { list: connections.join(", ") }));
  // sticky notes (plan 62), said as connections are
  const notes = [];
  if (found.notesAdded.length) notes.push(words("{count} added", { count: found.notesAdded.length }));
  if (found.notesChanged.length) notes.push(words("{count} changed", { count: found.notesChanged.length }));
  if (found.notesRemoved.length) notes.push(words("{count} removed", { count: found.notesRemoved.length }));
  if (notes.length) lines.push(words("Notes: {list}", { list: notes.join(", ") }));
  return lines.join("\n");
}
