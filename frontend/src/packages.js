// SPDX-License-Identifier: AGPL-3.0-or-later
// Packages of steps in the editor (plan 38; engine/packages.py): a package is drawn once as a frame and called from the
// flow by Run package. Pack makes one of a selection (its one way in and one way out go to a new Run package step, so
// the flow runs as before); Unpack puts the steps back; a frame folds in place. Each change is one step of undo.
import { addNode, dropNotesOf, edgeKey, findNode, PACKAGE_ENDS, record, STEP_SIZE } from "./graph.js";

export const BAD_NAME = "A package's name has 1 to 60 characters.";
export const NAME_TAKEN = "Another package has this name.";
export const PAD = 32;  // a frame around its steps
export const HEAD = 40;  // the frame's name and buttons above its steps
export const FOLDED_HEIGHT = HEAD + 24;  // a folded frame
const BELOW = 160;  // a package made of a selection goes below the flow
const NOT_INSIDE = ["loop", "approval", "formWait", "runPackage"];  // as engine/packages.py, with every start

function list(graph) {
  return graph.definition.packages || [];
}

function find(graph, packageId) {
  return list(graph).find((one) => one.id === packageId);
}

function inside(graph, packageId) {
  return graph.definition.nodes.filter((node) => node.package === packageId);
}

export function members(graph, packageId) {
  return inside(graph, packageId).map((node) => node.id);
}

export function ends(graph, packageId) {
  const nodes = inside(graph, packageId);
  return PACKAGE_ENDS.map((type) => nodes.find((node) => node.type === type)?.id);
}

export function callers(graph, packageId) {
  return graph.definition.nodes.filter((node) => node.type === "runPackage" && node.params?.package === packageId)
    .map((node) => node.id);
}

// A name no other package has: `word` (the reader's word for a package), then "word 2", ...
function newName(graph, word = "Package") {
  const taken = new Set(list(graph).map((one) => one.name.trim().toLowerCase()));
  if (!taken.has(word.toLowerCase())) return word;
  for (let number = 2; ; number += 1) if (!taken.has(`${word} ${number}`.toLowerCase())) return `${word} ${number}`;
}

// The steps `gone` taken out, with every connection of them.
function dropSteps(graph, gone) {
  graph.definition.edges = graph.definition.edges.filter((edge) => !gone.has(edge.from) && !gone.has(edge.to));
  graph.definition.nodes = graph.definition.nodes.filter((node) => !gone.has(node.id));
  dropNotesOf(graph, gone);  // their sticky notes too (review of plan 62: a save was refused after)
}

// The packages `packageIds` taken out of the list (no list left when it is empty).
function dropPackages(graph, packageIds) {
  graph.definition.packages = list(graph).filter((one) => !packageIds.includes(one.id));
  if (!graph.definition.packages.length) delete graph.definition.packages;
}

function made(graph, name) {
  const id = globalThis.crypto.randomUUID();
  graph.definition.packages = [...list(graph), { id, name, folded: false }];
  return id;
}

function addEnd(graph, types, type, packageId, x, y) {
  const end = addNodeQuietly(graph, types[type], { x, y });
  end.package = packageId;
  return end.id;
}

// addNode records a step of undo; a package's change is one step: take the record back out
function addNodeQuietly(graph, type, position) {
  const node = addNode(graph, type, position);
  graph.past.pop();
  return node;
}

// The box of `nodes`; `sizeOf(id)` gives a step's size as the canvas measured it (a long name makes it wider), null
// before it is measured: then about a step.
function box(nodes, sizeOf = null) {
  const size = (node) => sizeOf?.(node.id) || STEP_SIZE;
  return { left: Math.min(...nodes.map((node) => node.position[0])),
    top: Math.min(...nodes.map((node) => node.position[1])),
    right: Math.max(...nodes.map((node) => node.position[0] + size(node).width)),
    bottom: Math.max(...nodes.map((node) => node.position[1] + size(node).height)) };
}

// Pack the steps `ids`: {ok, packageId, runId}, or {ok: false, reason} when it cannot keep the flow as it runs.
export function pack(graph, ids, types, word = "Package") {
  const chosen = new Set(ids);
  const nodes = graph.definition.nodes.filter((node) => chosen.has(node.id));
  if (!nodes.length) return { ok: false, reason: "empty" };
  if (nodes.some((node) => types[node.type]?.group === "trigger")) return { ok: false, reason: "has_trigger" };
  if (nodes.some((node) => node.package)) return { ok: false, reason: "has_package" };
  // a package holds no Loop, Approval or call of a package (review of plan 38)
  if (nodes.some((node) => NOT_INSIDE.includes(node.type))) {
    return { ok: false, reason: "has_loop_or_approval" };
  }
  const into = graph.definition.edges.filter((edge) => chosen.has(edge.to) && !chosen.has(edge.from));
  const out = graph.definition.edges.filter((edge) => chosen.has(edge.from) && !chosen.has(edge.to));
  if (new Set(into.map((edge) => `${edge.to}:${edge.input}`)).size > 1) return { ok: false, reason: "one_way_in" };
  if (new Set(out.map((edge) => `${edge.from}:${edge.output}`)).size > 1) return { ok: false, reason: "one_way_out" };
  record(graph);
  const area = box(nodes);
  const packageId = made(graph, newName(graph, word));
  const run = addNodeQuietly(graph, types.runPackage, { x: area.left, y: area.top });
  run.params.package = packageId;
  const shift = area.bottom - area.top + BELOW + HEAD;
  for (const node of nodes) {
    node.package = packageId;
    node.position = [node.position[0] + STEP_SIZE.width + PAD * 2, node.position[1] + shift];
  }
  const middle = area.top + shift + (area.bottom - area.top - STEP_SIZE.height) / 2;
  const input = addEnd(graph, types, "packageInput", packageId, area.left, middle);
  const output = addEnd(graph, types, "packageOutput", packageId, area.right + (STEP_SIZE.width + PAD) * 2, middle);
  const others = graph.definition.edges.filter((edge) => !into.includes(edge) && !out.includes(edge));
  const entry = into[0];
  const exit = out[0];
  graph.definition.edges = [
    ...others,
    ...into.map((edge) => ({ ...edge, to: run.id, input: "main" })),
    ...out.map((edge) => ({ ...edge, from: run.id, output: "main" })),
    ...(entry ? [{ from: input, output: "main", to: entry.to, input: entry.input }] : []),
    ...(exit ? [{ from: exit.from, output: exit.output, to: output, input: "main" }] : []),
  ];
  return { ok: true, packageId, runId: run.id, across: across(graph, chosen) };
}

// The steps whose expressions name a step on the other side of the frame (a package sees only its input and its own
// steps: review of plan 38, I8): the editor says so after Pack.
function across(graph, chosen) {
  const names = new Map(graph.definition.nodes.map((node) => [node.name, chosen.has(node.id)]));
  const named = (node) => [...JSON.stringify(node.params || {}).matchAll(/steps\[\\?["']([^"'\\]+)\\?["']\]/g)]
    .map((found) => found[1]);
  return graph.definition.nodes.filter((node) => named(node)
    .some((name) => names.has(name) && names.get(name) !== chosen.has(node.id))).map((node) => node.id);
}

// Unpack: {done, callers}. With one Run package it is put back in its place (as Pack made it); with none the frame and
// its ends go; with several, nothing happens unless `drop` (they are deleted, their connections with them).
export function unpack(graph, packageId, { drop = false } = {}) {
  const calling = callers(graph, packageId);
  if (calling.length > 1 && !drop) return { done: false, callers: calling.length };
  record(graph);
  const [input, output] = ends(graph, packageId);
  let edges = graph.definition.edges;
  if (calling.length === 1) {
    const [run] = calling;
    const into = edges.filter((edge) => edge.to === run);
    const out = edges.filter((edge) => edge.from === run);
    const starts = edges.filter((edge) => edge.from === input);
    const finishes = edges.filter((edge) => edge.to === output);
    edges = [
      ...edges.filter((edge) => ![run, input, output].includes(edge.from) && ![run, input, output].includes(edge.to)),
      ...into.flatMap((edge) => starts.map((start) => ({ ...edge, to: start.to, input: start.input }))),
      ...finishes.flatMap((finish) => out.map((edge) => ({ ...edge, from: finish.from, output: finish.output }))),
    ];
  }
  graph.definition.edges = edges;
  dropSteps(graph, new Set([input, output, ...calling]));
  for (const node of graph.definition.nodes) if (node.package === packageId) delete node.package;
  dropPackages(graph, [packageId]);
  return { done: true, callers: calling.length };
}

// A package deleted whole (the owner, 7. 12.): its steps and ends, its frame, and the Run package steps that call it,
// with every connection of them; one step of Undo. {steps, callers}: how many of each went.
export function deletePackage(graph, packageId) {
  const steps = members(graph, packageId);
  const calling = callers(graph, packageId);
  record(graph);
  dropSteps(graph, new Set([...steps, ...calling]));
  dropPackages(graph, [packageId]);
  return { steps: steps.length, callers: calling.length };
}

// The packages all of whose steps are among `ids`: chosen whole (the owner, 7. 12.: a package chosen with steps
// outside it; its frame is marked, and it goes whole when they are removed).
export function wholeIn(graph, ids) {
  const chosen = new Set(ids);
  return list(graph).map((one) => one.id).filter((id) => {
    const steps = members(graph, id);
    return steps.length > 0 && steps.every((member) => chosen.has(member));
  });
}

// The chosen steps removed, one step of Undo: a package chosen whole goes whole (deletePackage: its frame and the
// Run package steps that call it); of one chosen in part, the ends stay (they go only with Unpack). {removed,
// callers}: how many steps went, and how many calls of a package gone went though they were not chosen.
export function removeChosen(graph, ids, edgeIds = []) {
  const whole = wholeIn(graph, ids);
  const calling = [...new Set(whole.flatMap((id) => callers(graph, id)))];
  const kept = new Set(graph.definition.nodes.filter((node) => node.package && !whole.includes(node.package)
    && PACKAGE_ENDS.includes(node.type)).map((node) => node.id));
  const gone = new Set([...ids.filter((id) => !kept.has(id)), ...calling]);
  const removed = graph.definition.nodes.filter((node) => gone.has(node.id)).length;
  const cut = new Set(edgeIds);  // the connections chosen with them (review of plan 61, M8)
  if (!removed && !graph.definition.edges.some((edge) => cut.has(edgeKey(edge)))) return { removed: 0, callers: 0 };
  record(graph);
  graph.definition.edges = graph.definition.edges.filter((edge) => !cut.has(edgeKey(edge)));
  dropSteps(graph, gone);
  if (whole.length) dropPackages(graph, whole);
  return { removed, callers: calling.filter((id) => !ids.includes(id)).length };
}

// A frame folded or unfolded; the packages under it move up or down by as much as it shrank or grew, so that they
// keep their gap (the owner, 7. 12.); one step of Undo.
// The frames as the canvas draws them (`sizeOf`, `headOf`); the loose steps under the frame move too (review of plan
// 61, M11: they stayed and the unfolded frame covered them).
export function fold(graph, packageId, folded, sizeOf = null, headOf = null) {
  const found = find(graph, packageId);
  if (!found || found.folded === folded) return false;
  record(graph);
  const before = frameOf(graph, packageId, sizeOf, headOf);
  found.folded = folded;
  const after = frameOf(graph, packageId, sizeOf, headOf);
  const by = after.height - before.height;
  if (by) {
    const across = (x, width) => x < before.x + before.width && x + width > before.x;
    const under = list(graph).filter((one) => one.id !== packageId).filter((one) => {
      const frame = frameOf(graph, one.id, sizeOf, headOf);
      return frame.y >= before.y + before.height && across(frame.x, frame.width);
    }).map((one) => one.id);
    for (const node of graph.definition.nodes) {
      const size = sizeOf?.(node.id) || STEP_SIZE;
      const loose = !node.package && node.position[1] >= before.y + before.height && across(node.position[0], size.width);
      if (under.includes(node.package) || loose) node.position = [node.position[0], node.position[1] + by];
    }
  }
  return true;
}

// A new empty package at `position`, with its two ends; its id.
export function newPackage(graph, position, types, word = "Package") {
  record(graph);
  const packageId = made(graph, newName(graph, word));
  addEnd(graph, types, "packageInput", packageId, position.x, position.y);
  addEnd(graph, types, "packageOutput", packageId, position.x + STEP_SIZE.width * 2, position.y);
  return packageId;
}

// null when renamed; else why not (a sentence to translate).
export function renamePackage(graph, packageId, name) {
  const clean = String(name || "").trim();
  if (!clean || clean.length > 60) return BAD_NAME;
  if (list(graph).some((one) => one.id !== packageId && one.name.trim().toLowerCase() === clean.toLowerCase())) {
    return NAME_TAKEN;
  }
  const found = find(graph, packageId);
  if (!found || found.name === clean) return null;
  record(graph);
  found.name = clean;
  return null;
}

// A step dropped into a frame joins its package, dropped out leaves it: only while it has no connection (one would
// cross the frame), never a package's end; whether it did.
export function joinPackage(graph, nodeId, packageId, { quiet = false } = {}) {
  const node = findNode(graph, nodeId);
  if (!node || PACKAGE_ENDS.includes(node.type) || (node.package || null) === packageId) return false;
  if (graph.definition.edges.some((edge) => edge.from === nodeId || edge.to === nodeId)) return false;
  if (packageId !== null && !find(graph, packageId)) return false;
  if (!quiet) record(graph);  // quiet: in the step of undo of the move that dropped it (review of plan 38)
  if (packageId === null) delete node.package;
  else node.package = packageId;
  return true;
}

// The frame of a package on the canvas: its steps' box with room for its head; folded, a block where it begins.
// `sizeOf(id)`: the steps' measured sizes (the canvas), so a wide step never sticks out of its frame.
// `headOf(id)`: the width its head takes as drawn (name, count, buttons): never narrower (the owner, 7. 12.: folded,
// the name did not fit).
export function frameOf(graph, packageId, sizeOf = null, headOf = null) {
  const nodes = inside(graph, packageId);
  const head = Math.ceil(headOf?.(packageId) || 0);
  if (!nodes.length) return { x: 0, y: 0, width: Math.max(STEP_SIZE.width + PAD * 2, head), height: HEAD + PAD };
  const area = box(nodes, sizeOf);
  const x = area.left - PAD;
  const y = area.top - PAD - HEAD;
  if (find(graph, packageId)?.folded) {
    return { x, y, width: Math.max(STEP_SIZE.width + PAD * 2, head), height: FOLDED_HEIGHT };
  }
  return { x, y, width: Math.max(area.right - area.left + PAD * 2, head),
    height: area.bottom - area.top + PAD * 2 + HEAD };
}

// The package a new step of `type` belongs to (the owner, 7. 12.: a step added to a package stayed out of it): the
// package of the step it is connected from or to (`link`, as Steps was opened), else the frame `point` is in; never
// for a start, a package's end or a step no package may hold.
export function packageFor(graph, point, link, type, sizeOf = null, headOf = null) {
  if (!type || type.group === "trigger" || NOT_INSIDE.includes(type.type) || PACKAGE_ENDS.includes(type.type)) {
    return null;
  }
  if (link?.node) return findNode(graph, link.node)?.package || null;
  return packageAt(graph.definition, point, sizeOf, headOf);  // the frames as drawn (review of 7. 12.)
}

// The package whose unfolded frame holds `point` (a step dropped there joins it), or null.
// `sizeOf`, `headOf`: the frame as the canvas draws it, its steps' and its head's sizes (part D's review of 7. 12.:
// a step dropped by a wide step or under a long name stayed out of the frame it was seen in).
export function packageAt(definition, point, sizeOf = null, headOf = null) {
  const graph = { definition };
  const found = list(graph).filter((one) => !one.folded).find((one) => {
    const frame = frameOf(graph, one.id, sizeOf, headOf);
    return point.x >= frame.x && point.x <= frame.x + frame.width
      && point.y >= frame.y && point.y <= frame.y + frame.height;
  });
  return found ? found.id : null;
}

// A frame dragged by (dx, dy): its steps with it, one step of undo; whether it moved.
export function moveFrame(graph, packageId, dx, dy) {
  const moved = inside(graph, packageId);
  if (!moved.length || (!Math.round(dx) && !Math.round(dy))) return false;
  record(graph);
  for (const node of moved) node.position = [Math.round(node.position[0] + dx), Math.round(node.position[1] + dy)];
  return true;
}
