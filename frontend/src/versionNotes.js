// SPDX-License-Identifier: AGPL-3.0-or-later
// A version's notes as a save offers them (the owner, 7. 12.: the name and notes of a version, asked at its save):
// what the editor's content changed against the version in that environment (none yet: every step is added), one
// line for each kind. `theirs` undefined: that version could not be read, so no notes rather than every step "Added"
// (review of 7. 12.). Never longer than the server takes them: a save of a hundred new steps was refused for the notes the
// editor itself had offered (audit of 24. 12. 2026).
import { diff } from "./changes.js";
import { t } from "./texts.js";

export const MAX_NOTE = 2000;  // models/workflows.MAX_VERSION_NOTE
const MOST_NAMES = 450;  // letters of one line's names

function listed(nodes) {
  const names = nodes.map((node) => node.name);
  let shown = 1;
  for (let size = names[0].length; shown < names.length; shown += 1) {
    size += names[shown].length + 2;
    if (size > MOST_NAMES) break;
  }
  const said = names.slice(0, shown).join(", ");
  return shown === names.length ? said : t("{names} and {count} more", { names: said, count: names.length - shown });
}

export function notesOf(mine, theirs) {
  if (theirs === undefined) return "";
  const found = diff(mine, theirs || { nodes: [], edges: [] });
  const lines = [];
  if (found.added.length) lines.push(t("Added: {names}", { names: listed(found.added) }));
  if (found.changed.length) lines.push(t("Changed: {names}", { names: listed(found.changed.map((one) => one.node)) }));
  if (found.removed.length) lines.push(t("Removed: {names}", { names: listed(found.removed) }));
  // how many of each: "1 added, 2 removed", "" for none
  const counted = (added, changed, removed) => [added && t("{count} added", { count: added }),
    changed && t("{count} changed", { count: changed }), removed && t("{count} removed", { count: removed })];
  const packages = (change) => found.packages.filter((one) => one.change === change).length;
  const switched = found.edgesOff.length + found.edgesOn.length;
  const kinds = [
    ["Packages: {list}", counted(packages("added"), packages("renamed"), packages("removed"))],
    ["Connections: {list}", theirs ? [...counted(found.edgesAdded.length, 0, found.edgesRemoved.length),
      switched && t("{count} turned off or on", { count: switched })] : []],
    ["Notes: {list}", counted(found.notesAdded.length, found.notesChanged.length, found.notesRemoved.length)],  // plan 62
  ];
  for (const [line, parts] of kinds) {
    const said = parts.filter(Boolean).join(", ");
    if (said) lines.push(t(line, { list: said }));
  }
  return lines.join("\n").slice(0, MAX_NOTE);
}
