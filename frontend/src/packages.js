// SPDX-License-Identifier: AGPL-3.0-or-later
// Packages of steps in the editor (plan 38; engine/packages.py): a package is drawn once as a frame and called from the
// flow by Run package. Pack makes one of a selection (its one way in and one way out go to a new Run package step, so
// the flow runs as before); Unpack puts the steps back; a frame folds in place. Each change is one step of undo.
// What is refused says why: a sentence to translate (its values: graph.LIMITS).
import { dropSteps, edgeKey, findNode, freeName, newId, newNode, PACKAGE_ENDS, record, remove, roomFor, STEP_SIZE,
  TOO_MANY } from "./graph.js";
import { reads } from "./stepNames.js";

export const BAD_NAME = "A package's name has 1 to 60 characters.";
export const NAME_TAKEN = "Another package has this name.";
export const PAD = 32;  // a frame around its steps
export const HEAD = 40;  // the frame's name and buttons above its steps
export const FOLDED_HEIGHT = HEAD + 24;  // a folded frame
const BELOW = 160;  // a package made of a selection goes below the flow
const NOT_INSIDE = ["loop", "approval", "formWait", "runPackage"];  // as engine/packages.py, with every start

// Why a package holds no step of `type`; null when it may.
export function whyNotInside(type) {
  if (type?.group === "trigger") return "A start cannot go into a package.";
  return NOT_INSIDE.includes(type?.type) ? "A Loop, an Approval, a Form or a Run package cannot go into a package." : null;
}

function list(graph) {
  return graph.definition.packages || [];
}

function find(graph, packageId) {
  return list(graph).find((one) => one.id === packageId);
}

function inside(graph, packageId) {
  return graph.definition.nodes.filter((node) => node.package === packageId);
}

// The type of a step as its window shows it: Run package chooses among the workflow's `packages`; `none`: no choice yet.
export function typeFor(node, types, packages, none) {
  const type = types[node.type];
  if (node.type !== "runPackage") return type;
  const choices = [{ value: "", label: none }, ...(packages || []).map((one) => ({ value: one.id, label: one.name }))];
  return { ...type, params: type.params.map((param) => (param.kind === "package" ? { ...param, kind: "choice", choices } : param)) };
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

// The packages `packageIds` taken out of the list (no list left when it is empty).
function dropPackages(graph, packageIds) {
  graph.definition.packages = list(graph).filter((one) => !packageIds.includes(one.id));
  if (!graph.definition.packages.length) delete graph.definition.packages;
}

// A new package's id; its name `word` (the reader's word for a package), or "word 2", ... when another has it.
function made(graph, word) {
  const id = newId();
  const taken = new Set(list(graph).map((one) => one.name.trim().toLowerCase()));
  graph.definition.packages = [...list(graph), { id, name: freeName(taken, word), folded: false }];
  return id;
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

// Pack the steps `ids`: {packageId, runId, across}, the package, its Run package step and the steps outside that read a
// packed one; {refused: why} when it cannot keep the flow as it runs.
export function pack(graph, ids, types, word = "Package") {
  const chosen = new Set(ids);
  const nodes = graph.definition.nodes.filter((node) => chosen.has(node.id));
  if (!nodes.length) return { refused: "Choose the steps to pack first." };
  if (nodes.some((node) => node.package)) return { refused: "These steps are in a package already." };
  const refused = nodes.map((node) => whyNotInside(types[node.type])).find(Boolean);
  if (refused) return { refused };
  if (!roomFor(graph, 3, 2)) return { refused: TOO_MANY };
  const into = graph.definition.edges.filter((edge) => chosen.has(edge.to) && !chosen.has(edge.from));
  const out = graph.definition.edges.filter((edge) => chosen.has(edge.from) && !chosen.has(edge.to));
  if (new Set(into.map((edge) => `${edge.to}:${edge.input}`)).size > 1
      || new Set(out.map((edge) => `${edge.from}:${edge.output}`)).size > 1) {
    return { refused: "Packing takes steps with one way in and one way out." };
  }
  record(graph);
  const area = box(nodes);
  const packageId = made(graph, word);
  const shift = area.bottom - area.top + BELOW + HEAD;
  for (const node of nodes) {
    node.package = packageId;
    node.position = [node.position[0] + STEP_SIZE.width + PAD * 2, node.position[1] + shift];
  }
  const run = newNode(graph, types.runPackage, { x: area.left, y: area.top });
  run.params.package = packageId;
  const middle = area.top + shift + (area.bottom - area.top - STEP_SIZE.height) / 2;
  const { id: input } = newNode(graph, types.packageInput, { x: area.left, y: middle }, packageId);
  const { id: output } = newNode(graph, types.packageOutput, { x: area.right + (STEP_SIZE.width + PAD) * 2, y: middle },
    packageId);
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
  // these get nothing from a packed step now; a package's steps read those before its call (engine/packages.py)
  const names = new Set(nodes.map((node) => node.name));
  const across = graph.definition.nodes.filter((node) => !node.package && reads(node, names)).map((node) => node.id);
  return { packageId, runId: run.id, across };
}

// The connections as they lead once the ends of a package and its one Run package step (`run`) are gone: each way in
// goes on as the input's did, each way out begins where the output's ended, a way straight through leads through; off
// when either of its halves was. What left the call's output Error led from the whole package: it goes.
function joined(edges, run, input, output) {
  const into = edges.filter((edge) => edge.to === run);
  const out = edges.filter((edge) => edge.from === run && edge.output !== "error");
  const made = new Map(edges.filter((edge) => ![run, input, output].includes(edge.from)
    && ![run, input, output].includes(edge.to)).map((edge) => [edgeKey(edge), edge]));
  const lead = (from, to, halves) => {
    const edge = { from: from.from, output: from.output, to: to.to, input: to.input };
    const off = halves.some((half) => half.disabled);
    if (!off || !made.has(edgeKey(edge))) made.set(edgeKey(edge), off ? { ...edge, disabled: true } : edge);
  };
  for (const start of edges.filter((edge) => edge.from === input)) {
    for (const before of into) {
      if (start.to !== output) lead(before, start, [before, start]);
      else for (const after of out) lead(before, after, [before, start, after]);
    }
  }
  for (const finish of edges.filter((edge) => edge.to === output && edge.from !== input)) {
    for (const after of out) lead(finish, after, [finish, after]);
  }
  return [...made.values()];
}

// Unpack: {done, callers}. With one Run package it is put back in its place (as Pack made it), turned off when that
// step was; with none the frame and its ends go; with several, nothing happens unless `drop` (they are deleted, their
// connections with them).
export function unpack(graph, packageId, { drop = false } = {}) {
  const calling = callers(graph, packageId);
  if (calling.length > 1 && !drop) return { done: false, callers: calling.length };
  record(graph);
  const [input, output] = ends(graph, packageId);
  const off = calling.length === 1 && findNode(graph, calling[0]).settings?.disabled === true;
  if (calling.length === 1) graph.definition.edges = joined(graph.definition.edges, calling[0], input, output);
  dropSteps(graph, new Set([input, output, ...calling]));
  for (const node of inside(graph, packageId)) {
    delete node.package;
    if (off) node.settings = { ...node.settings, disabled: true };
  }
  dropPackages(graph, [packageId]);
  return { done: true, callers: calling.length };
}

// A package deleted whole (the owner, 7. 12.): its steps and ends, its frame, and the Run package steps that call it,
// with every connection of them; one step of Undo.
export function deletePackage(graph, packageId) {
  record(graph);
  dropSteps(graph, new Set([...members(graph, packageId), ...callers(graph, packageId)]));
  dropPackages(graph, [packageId]);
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

// The chosen steps and connections removed (graph.remove), a package chosen whole with its frame and the Run package steps
// that call it (deletePackage); of one chosen in part, the ends stay. Whether any went.
export function removeChosen(graph, { nodes, edges }) {
  const packages = wholeIn(graph, nodes);
  const calling = packages.flatMap((id) => callers(graph, id));
  if (!remove(graph, { nodes: [...nodes, ...calling], edges, packages })) return false;
  dropPackages(graph, packages);
  return true;
}

// A frame folded or unfolded; the packages under it move up or down by as much as it shrank or grew, so that they
// keep their gap (the owner, 7. 12.); one step of Undo, or none (`quiet`: unfolded to show a step in it).
// The frames as the canvas draws them (`sizeOf`, `headOf`); the loose steps under the frame move too (review of plan
// 61, M11: they stayed and the unfolded frame covered them).
export function fold(graph, packageId, folded, sizeOf = null, headOf = null, { quiet = false } = {}) {
  const found = find(graph, packageId);
  if (!found || found.folded === folded) return false;
  if (!quiet) record(graph);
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

// A new empty package at `position`, with its two ends; its id, null when the workflow is full.
export function newPackage(graph, position, types, word = "Package") {
  if (!roomFor(graph, 2)) return null;
  record(graph);
  const packageId = made(graph, word);
  newNode(graph, types.packageInput, position, packageId);
  newNode(graph, types.packageOutput, { x: position.x + STEP_SIZE.width * 2, y: position.y }, packageId);
  return packageId;
}

// null when renamed; else why not.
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

// A step dropped into a frame joins its package, dropped out leaves it, in the step of undo of the move that dropped it
// (review of plan 38): only while it has no connection (one would cross the frame), never a package's end nor a step no
// package holds; whether it did.
export function joinPackage(graph, nodeId, packageId, types) {
  const node = findNode(graph, nodeId);
  if (!node || PACKAGE_ENDS.includes(node.type) || (node.package || null) === packageId) return false;
  if (graph.definition.edges.some((edge) => edge.from === nodeId || edge.to === nodeId)) return false;
  if (packageId !== null && (!find(graph, packageId) || whyNotInside(types[node.type]))) return false;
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
  if (!type || whyNotInside(type) || PACKAGE_ENDS.includes(type.type)) return null;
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
