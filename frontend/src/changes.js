// SPDX-License-Identifier: AGPL-3.0-or-later
// Changes and merge (design of the editor, E6). diff(mine, theirs): what the editor's content
// (mine) changed against a version (theirs) - steps added, removed and changed (which parameters,
// old and new value, and the credentials of its slots; a moved step is no change; steps are matched by id) and
// connections added and removed. merge(theirs, mine, found, suffix): their version as it is, and beside it (right of its
// steps, in the same layout as mine) copies of my added and changed steps with the connections
// between them; a copy whose name their version has gets the suffix. What is not copied, notTaken() names.
import { copyOf } from "./exact.js";
import { MAX_NOTES, PACKAGE_ENDS, STEP_SIZE, edgeKey, freeName, freeNoteId, newId } from "./graph.js";
import { sameNote } from "./notes.js";
import { paramsRenamed } from "./stepNames.js";

const SAME = (one, other) => JSON.stringify(one) === JSON.stringify(other);
// A step's settings as the editor makes them: who chose the workflow of an Action on failure is the
// server's (it adds set_by on a save), so it is no change (review of plan 17, minor 1).
function asMade(settings) {
  const action = settings?.on_failure;
  if (!action || !("set_by" in action)) return settings;
  const { set_by: _chooser, ...made } = action;
  return { ...settings, on_failure: made };
}
const GAP = 120;

export function diff(mine, theirs) {
  const theirsById = new Map(theirs.nodes.map((node) => [node.id, node]));
  const mineIds = new Set(mine.nodes.map((node) => node.id));
  const added = mine.nodes.filter((node) => !theirsById.has(node.id));
  const removed = theirs.nodes.filter((node) => !mineIds.has(node.id));
  const changed = [];
  for (const node of mine.nodes) {
    const old = theirsById.get(node.id);
    if (!old) continue;
    const names = [...new Set([...Object.keys(old.params || {}), ...Object.keys(node.params || {})])];
    const params = names.filter((name) => !SAME(old.params?.[name], node.params?.[name]))
      .map((name) => ({ name, from: old.params?.[name] ?? null, to: node.params?.[name] ?? null }));
    const renamed = old.name === node.name ? null : { from: old.name, to: node.name };
    // its credentials, slot by slot: the id chosen before and now (none is null; TODO: they were left out)
    const before = old.credentials || {};
    const now = node.credentials || {};
    const credentials = [...new Set([...Object.keys(before), ...Object.keys(now)])]
      .map((slot) => ({ slot, from: before[slot] ?? null, to: now[slot] ?? null }))
      .filter((one) => one.from !== one.to);
    // a step that joined or left a package (plan 38; review I6): which package before and now
    const packaged = (old.package || null) === (node.package || null) ? null
      : { from: old.package || null, to: node.package || null };
    if (params.length || renamed || credentials.length || !SAME(asMade(old.settings), asMade(node.settings))
        || old.type !== node.type || packaged) {
      // turned off or on (the owner, 4. 12.; review M3): said as a connection's switch is
      const wasOff = old.settings?.disabled === true;
      const isOff = node.settings?.disabled === true;
      let turned = null;
      if (wasOff !== isOff) turned = isOff ? "off" : "on";
      changed.push({ node, renamed, params, credentials, packaged, switched: turned });
    }
  }
  const theirsEdges = new Map(theirs.edges.map((edge) => [edgeKey(edge), edge]));
  const mineEdges = new Set(mine.edges.map(edgeKey));
  // A connection in both whose state differs (design of the editor, E7): off or on in mine.
  const switched = mine.edges.filter((edge) => theirsEdges.has(edgeKey(edge))
    && Boolean(edge.disabled) !== Boolean(theirsEdges.get(edgeKey(edge)).disabled));
  return {
    added, removed, changed, packages: packageChanges(mine, theirs),
    edgesAdded: mine.edges.filter((edge) => !theirsEdges.has(edgeKey(edge))),
    edgesRemoved: theirs.edges.filter((edge) => !mineEdges.has(edgeKey(edge))),
    edgesOff: switched.filter((edge) => edge.disabled),
    edgesOn: switched.filter((edge) => !edge.disabled),
    ...noteChanges(mine, theirs),
  };
}

// Whether a comparison found nothing (a moved step, a folded package are no change).
export function nothingIn(found) {
  return Object.values(found).every((list) => !list.length);
}

// The sticky notes added, changed (their text or place) and removed (plan 62).
function noteChanges(mine, theirs) {
  const before = new Map((theirs.notes || []).map((one) => [one.id, one]));
  const now = new Map((mine.notes || []).map((one) => [one.id, one]));
  return {
    notesAdded: [...now.values()].filter((one) => !before.has(one.id)),
    notesChanged: [...now.values()].filter((one) => before.has(one.id) && !sameNote(one, before.get(one.id))),
    notesRemoved: [...before.values()].filter((one) => !now.has(one.id)),
  };
}

// My added and changed notes beside their version's: stuck to a step their version has, or to the copy of mine (`ids`:
// my step's id → its copy's); a note of a step that came over in neither way stays out (plan 62).
function withNotes(result, found, ids) {
  const steps = new Set(result.nodes.map((node) => node.id));
  for (const note of [...(found.notesAdded || []), ...(found.notesChanged || [])]) {
    if ((result.notes || []).length >= MAX_NOTES) break;  // the server's limit (review of plan 62)
    const copy = { ...copyOf(note), id: freeNoteId(result) };
    if (note.step) {
      copy.step = ids.get(note.step) || note.step;  // a copy of my step is among the result's steps too
      if (!steps.has(copy.step)) continue;
    }
    result.notes = [...(result.notes || []), copy];
  }
  return result;
}

// The packages added, removed or renamed (folding is how one looks at it, no change; plan 38, review I6).
function packageChanges(mine, theirs) {
  const before = new Map((theirs.packages || []).map((one) => [one.id, one]));
  const now = new Map((mine.packages || []).map((one) => [one.id, one]));
  return [
    ...[...now.values()].filter((one) => !before.has(one.id)).map((one) => ({ id: one.id, name: one.name, change: "added" })),
    ...[...before.values()].filter((one) => !now.has(one.id))
      .map((one) => ({ id: one.id, name: one.name, change: "removed" })),
    ...[...now.values()].filter((one) => before.has(one.id) && before.get(one.id).name !== one.name)
      .map((one) => ({ id: one.id, name: one.name, change: "renamed", from: before.get(one.id).name })),
  ];
}

// My steps a merge copies: added and changed ones; a package's ends never come over alone (review of plan 38, I6): its
// steps come as steps of no package.
function pickedOf(found) {
  return [...found.added, ...found.changed.map((change) => change.node)].filter((node) => !PACKAGE_ENDS.includes(node.type));
}

// What of my changes a merge does not take over, for me to make again (design E6; audit of 24. 12. 2026: connections,
// packages and notes went without a word): the steps, notes and packages of `found`, and the connections by the names
// of their steps, {removed, edgesAdded, edgesRemoved, edgesOff, edgesOn: [{key, from, to}], packages, notes}.
export function notTaken(found, mine, theirs) {
  const copied = new Set(pickedOf(found).map((node) => node.id));
  const gone = new Set(found.removed.map((node) => node.id));
  const names = new Map([...theirs.nodes, ...mine.nodes].map((node) => [node.id, node.name]));
  const left = (edges) => edges.filter((edge) => !(copied.has(edge.from) && copied.has(edge.to)))
    .map((edge) => ({ key: edgeKey(edge), from: names.get(edge.from) ?? "?", to: names.get(edge.to) ?? "?" }));
  const stays = new Set([...copied, ...theirs.nodes.map((node) => node.id)]);
  return {
    removed: found.removed, packages: found.packages,
    edgesAdded: left(found.edgesAdded),
    edgesRemoved: left(found.edgesRemoved.filter((edge) => !gone.has(edge.from) && !gone.has(edge.to))),
    edgesOff: left(found.edgesOff), edgesOn: left(found.edgesOn),
    notesRemoved: found.notesRemoved,
    notesLost: [...found.notesAdded, ...found.notesChanged].filter((note) => note.step && !stays.has(note.step)),
  };
}

export function merge(theirs, mine, found, suffix) {
  const result = copyOf(theirs);
  const picked = pickedOf(found);
  if (!picked.length) return withNotes(result, found, new Map());
  const right = theirs.nodes.length ? Math.max(...theirs.nodes.map((node) => node.position[0])) + STEP_SIZE.width + GAP : 0;
  const top = theirs.nodes.length ? Math.min(...theirs.nodes.map((node) => node.position[1])) : 0;
  const left = Math.min(...picked.map((node) => node.position[0]));
  const high = Math.min(...picked.map((node) => node.position[1]));
  const taken = new Set(result.nodes.map((node) => node.name.toLowerCase()));
  const ids = new Map();
  const names = new Map();
  const copies = picked.map((node) => {
    const id = newId();
    ids.set(node.id, id);
    const name = freeName(taken, node.name, suffix);
    names.set(node.name, name);
    taken.add(name.toLowerCase());
    const copy = { ...copyOf(node), id, name,
      position: [right + (node.position[0] - left), top + (node.position[1] - high)] };
    delete copy.package;
    if (copy.type === "runPackage" && !(theirs.packages || []).some((one) => one.id === copy.params?.package)) {
      copy.params = { ...copy.params, package: "" };  // their version has no such package: chosen again
    }
    return copy;
  });
  for (const copy of copies) {
    copy.params = paramsRenamed(copy, names);  // a copy reads the copies of the steps it names
    // A copied start step runs the copy of a copied step On error (review of plan 17, minor 2).
    const action = copy.settings?.on_failure;
    if (action?.run === "step" && ids.has(action.node)) action.node = ids.get(action.node);
  }
  result.nodes.push(...copies);
  for (const edge of mine.edges) {
    if (ids.has(edge.from) && ids.has(edge.to)) {
      result.edges.push({ ...edge, from: ids.get(edge.from), to: ids.get(edge.to) });
    }
  }
  return withNotes(result, found, ids);
}
