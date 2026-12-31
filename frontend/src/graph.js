// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's graph (design of the editor, E2): the definition being edited (the format of
// design 0.1, 6.4), the version it stands on, the changes the reader makes to it, undo and redo, and whether it
// differs from what was last saved. Pure JavaScript: the canvas only draws it and reports what was done.
// packages.js, notes.js and pasting.js make their changes with it.

import { copyOf, parseExact } from "./exact.js";
import { paramsRenamed } from "./stepNames.js";
import { upgradeNode } from "./stepVersions.js";
import { t } from "./texts.js";

const HISTORY = 200; // undo steps kept
const HISTORY_SIZE = 50_000_000; // and their letters: 200 copies of a large workflow took 400 MB of a phone's memory
// A package's ends (plan 38): they come and go only with their package
export const PACKAGE_ENDS = ["packageInput", "packageOutput"];
// A step's box on the canvas, about (before the canvas measures it): a package's frame, Tidy up and a paste use it
export const STEP_SIZE = { width: 220, height: 72 };
// The server's limits of a workflow (definitions.py), and what it says over them
export const LIMITS = { steps: 500, edges: 2000 };
export const TOO_MANY = "A workflow has at most {steps} steps and {edges} connections.";
const MAX_NAME = 100;

// The content as it is, with the version it stands on: what a save sends or a step of Undo keeps.
export function now(graph) {
  return { content: JSON.stringify(graph.definition), base: graph.base };
}

// A change begins: what was, for Undo.
export function record(graph) {
  graph.past.push(now(graph));
  let size = graph.past.reduce((sum, one) => sum + one.content.length, 0);
  while (graph.past.length > HISTORY || (size > HISTORY_SIZE && graph.past.length > 1)) {
    size -= graph.past.shift().content.length;
  }
  graph.future = [];
}

// Whether `more` steps and connections still fit in the workflow.
export function roomFor(graph, more, edges = 0) {
  return graph.definition.nodes.length + more <= LIMITS.steps && graph.definition.edges.length + edges <= LIMITS.edges;
}

// A copy of a definition as the editor keeps it: lists always there, steps of version 1 brought along (plan 66: a
// draft, a version or a run from before the update), and a connection that is on has no "disabled" (only true is
// written, so off and on again is no change; review of plan 10, M5).
function clean(definition) {
  const copy = copyOf(definition);
  copy.nodes = (copy.nodes || []).map(upgradeNode);
  copy.edges = copy.edges || [];
  for (const edge of copy.edges) {
    if (edge.disabled !== true) delete edge.disabled;
  }
  for (const node of copy.nodes) {  // a step turned off the same way (the owner, 4. 12.)
    if (node.settings && node.settings.disabled !== true) delete node.settings.disabled;
  }
  return copy;
}

// `base`: the number of the version `definition` is. `bare`: the steps that came without settings, which one turned off
// and on again has none of either (review of 4. 12., M4).
export function createGraph(definition, base = null) {
  const graph = { definition: clean(definition), base, past: [], future: [], saved: "", bare: new Set() };
  graph.saved = now(graph).content;
  return graph;
}

// The person's draft in place of what is saved, as the editor opens: the beginning of the history, no step of it
// (Undo right after the opening took the whole draft away, on the server too; audit of 24. 12. 2026).
export function openDraft(graph, definition, base, types) {
  graph.definition = clean(definition);
  graph.base = base;
  dropLostEdges(graph, types);
}

export function edgeKey(edge) {
  return `${edge.from}:${edge.output}->${edge.to}:${edge.input}`;
}

export function findNode(graph, id) {
  return graph.definition.nodes.find((node) => node.id === id);
}

// A name as the server takes it (definitions.MAX_NAME, str.isprintable): a no-break space of a web page is a space,
// what nobody sees goes, `most` letters at most.
export function nameOf(text, most = MAX_NAME) {
  const seen = String(text).replace(/[\p{Z}\s]/gu, " ").replace(/\p{C}/gu, "").trim();
  return [...seen].slice(0, most).join("").trim();
}

// `name` when it is not among `taken` (lower case), else with `suffix`, then a number at its end, cut so that all fits.
export function freeName(taken, name, suffix = "") {
  const wanted = nameOf(name);
  const ending = (end) => nameOf(wanted, MAX_NAME - end.length) + end;
  const isFree = (one) => !taken.has(one.toLowerCase());
  const free = [wanted, ending(suffix)].find(isFree);
  if (free !== undefined) return free;
  let number = 2;
  while (!isFree(ending(`${suffix} ${number}`))) number += 1;
  return ending(`${suffix} ${number}`);
}

// A name no other step has (names are unique, design 0.1, 6.4): the label, then "label 2", ...
export function uniqueName(graph, label, except = null) {
  return freeName(new Set(graph.definition.nodes.filter((node) => node.id !== except)
    .map((node) => node.name.trim().toLowerCase())), label);
}

// A random UUID. crypto.randomUUID is there over https and on localhost only: over http:// in somebody's own network no
// step could be added (audit of 24. 12. 2026).
export function newId() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

export function defaultOf(param) {
  return copyOf(param.default);
}

// How far steps put at `places` ([[x, y], …]) go aside, each time by ASIDE, until none covers more than half of a step
// that is there: a second paste lay exactly over the first, and a schedule nobody saw ran too (audit of 24. 12. 2026).
const ASIDE = 40;
export function aside(graph, places) {
  const over = (by) => graph.definition.nodes.some((node) => places.some((place) =>
    Math.abs(node.position[0] - place[0] - by) < STEP_SIZE.width / 2
    && Math.abs(node.position[1] - place[1] - by) < STEP_SIZE.height / 2));
  let by = 0;
  while (over(by)) by += ASIDE;
  return by;
}

// A new step in the change being made, in the package `into` when one is given.
export function newNode(graph, type, position, into = null) {
  const by = aside(graph, [[position.x, position.y]]);
  const node = {
    id: newId(), name: uniqueName(graph, type.label), type: type.type, type_version: type.type_version ?? 1,
    position: [Math.round(position.x + by), Math.round(position.y + by)],
    // a setting that came later may begin otherwise than what it means where it is missing (Extract from file, plan 95)
    params: Object.fromEntries(type.params.map((param) => [param.name, param.initial ?? defaultOf(param)])), credentials: {}, settings: {},
  };
  if (into) node.package = into;
  graph.definition.nodes.push(node);
  return node;
}

// `link`: the connection let go on the canvas that the step is added from (the owner, 30. 11.), its step,
// handle and side ("source": an output, the new step comes after it; "target": an input, it comes before);
// connected when it may be, in the same step of undo as the step. `into`: the package it belongs to
// (packages.packageFor). null when the workflow is full.
export function addNode(graph, type, position, { link = null, types = null, into = null } = {}) {
  if (!roomFor(graph, 1)) return null;
  record(graph);
  const node = newNode(graph, type, position, into);
  if (link && types) {
    const edge = link.side === "target"
      ? { from: node.id, output: type.outputs[0], to: link.node, input: link.handle || "main" }
      : { from: link.node, output: link.handle || "main", to: node.id, input: type.inputs[0] };
    if (edge.output && edge.input && whyNot(graph, edge, types) === null) graph.definition.edges.push(edge);
  }
  return node;
}

// Steps moved ({id: [x, y]}: one dragged, several, a package's frame, Tidy up), one step of Undo; false when none moves.
export function moveAll(graph, positions) {
  const to = new Map(Object.entries(positions).map(([id, place]) => [id, place.map(Math.round)]));
  const moves = graph.definition.nodes.filter((node) => to.has(node.id)
    && (node.position[0] !== to.get(node.id)[0] || node.position[1] !== to.get(node.id)[1]));
  if (!moves.length) return false;
  record(graph);
  for (const node of moves) node.position = to.get(node.id);
  return true;
}

// The steps the connections `edges` lead to from `starts`, and those; `back`: the ones they lead from. As the server's
// loops.reached: who asks chooses the connections (without a turned-off one, without the ways back).
export function reached(starts, edges, back = false) {
  const [begin, end] = back ? ["to", "from"] : ["from", "to"];
  const next = new Map();
  for (const edge of edges) {
    if (!next.has(edge[begin])) next.set(edge[begin], []);
    next.get(edge[begin]).push(edge[end]);
  }
  const found = new Set(starts);
  for (const id of found) for (const one of next.get(id) || []) found.add(one);  // what is added is gone through too
  return found;
}

// A way back into a loop (plan 20): the only connection that may close a circle.
function isBack(graph, edge) {
  return edge.input === "back" && findNode(graph, edge.to)?.type === "loop";
}
function forwardOf(graph) {
  return graph.definition.edges.filter((edge) => !isBack(graph, edge));
}

// The steps of the batch of the loop `loop`: reached from its output batch, never through it, along the connections but
// the ways back (`forward`).
function batchOf(graph, loop, forward = forwardOf(graph)) {
  const inside = reached(forward.filter((edge) => edge.from === loop && edge.output === "batch").map((edge) => edge.to),
    forward.filter((edge) => edge.from !== loop));
  inside.delete(loop);
  return inside;
}

// Whether a way back from `step` may go into `loop`: a step of its batch, but not of a loop inside it
// (review of plan 20, I2: that one runs for each of the inner batches), as the server's check says.
function inBatch(graph, loop, step) {
  const inside = batchOf(graph, loop);
  if (!inside.has(step)) return false;
  return ![...inside].some((other) => findNode(graph, other)?.type === "loop" && batchOf(graph, other).has(step));
}

// Whether the connection `edge` would lead into a loop's batch from outside of it (a step after the loop connected
// from the batch as well: the batch goes on there).
function intoABatch(graph, edge) {
  const forward = [...forwardOf(graph), edge];
  return graph.definition.nodes.some((node) => {
    if (node.type !== "loop") return false;
    const inside = batchOf(graph, node.id, forward);
    if (!inside.has(edge.to) && !inside.has(edge.from)) return false;
    return forward.some((one) => inside.has(one.to) && !inside.has(one.from)
      && !(one.from === node.id && one.output === "batch"));
  });
}

// Why a connection may not be made, in the words the server refuses it with on a save (definitions.py), "" when there
// is nothing to say (no such output or input, the same step, the connection there already); null when it may.
export function whyNot(graph, edge, types) {
  const { from, output, to, input } = edge;
  const source = findNode(graph, from);
  const target = findNode(graph, to);
  if (!source || !target || from === to) return "";
  const sourceType = types[source.type];
  const targetType = types[target.type];
  if (!sourceType || !targetType || !outputsOf(source, sourceType).includes(output) || !targetType.inputs.includes(input)) {
    return "";
  }
  if (graph.definition.edges.some((found) => edgeKey(found) === edgeKey(edge))) return "";
  if (!roomFor(graph, 0, 1)) return TOO_MANY;
  if ((source.package || null) !== (target.package || null)) {
    return "A connection leads into or out of a package: Run package calls it.";
  }
  if (isBack(graph, edge)) {  // plan 20
    return inBatch(graph, to, from) ? null : "The way back into a loop comes from the steps of its batch.";
  }
  if (reached([to], forwardOf(graph)).has(from)) return "The connections go round in a circle."; // only a way back may
  return intoABatch(graph, edge) ? "A step of a loop's batch takes connections only from the batch's steps." : null;
}

// A connection from an output of one step to an input of another; false when it may not be made (whyNot).
export function connect(graph, from, output, to, input, types) {
  const edge = { from, output, to, input };
  if (whyNot(graph, edge, types) !== null) return false;
  record(graph);
  graph.definition.edges.push(edge);
  return true;
}

// The outputs a step has (plan 53): of a type whose rows are its outputs (Switch's cases; plan 66), those by the rows'
// ids and the others, as the server's NodeType.outputs_of.
// An optional output (plan 74: Switch's Other) is gone while its switch param is false; a step whose failed items go to
// the output Error has it too (NodeType.outputs_with).
export function outputsOf(node, type) {
  const optional = type?.optional_outputs || {};
  const own = countedOutputs(node, type).filter((name) => !(name in optional) || node?.params?.[optional[name]] !== false);
  return node?.settings?.on_error === "error_output" ? [...own, "error"] : own;
}

function countedOutputs(node, type) {
  if (!type?.counted_outputs) return type?.outputs || [];
  const value = node?.params?.[type.counted_outputs];
  const rows = Array.isArray(value) ? value
    : (type.params || []).find((param) => param.name === type.counted_outputs)?.default || [];
  const ids = rows.map((row) => String(row?.id ?? "")).filter((id) => /^[1-9]\d{0,3}$/.test(id));  // param_rows
  return [...new Set(ids), ...type.outputs];
}

export const UNARY = ["is_empty", "is_not_empty"];  // conditions that need no value (nodes/conditions.UNARY; plan 76)

// The names of a step's outputs on the canvas from its rows (the owner, 9. 12. 2026: a Switch's case "auto" names its
// output auto, not 1), {id: text}; none when the step says its numbers (params.labels), or for an empty case.
// A case of another condition than equals is named by its condition and value ("does not contain auto"), one that
// needs no value by its condition ("is empty"); plan 76.
export function caseLabels(node, type) {
  const counted = (type?.params || []).find((param) => param.name === type?.counted_outputs);
  if (!counted || node?.params?.labels === "number") return {};
  const valueColumn = (counted.columns || []).find((one) => one.kind !== "choice")?.name || "value";
  const conditions = (counted.columns || []).find((one) => one.name === "operator")?.choices || [];
  const said = (operator) => conditions.find((one) => one.value === operator)?.label || operator;
  const rows = Array.isArray(node?.params?.[type.counted_outputs]) ? node.params[type.counted_outputs] : [];
  const named = rows.map((row) => {
    const text = typeof row?.[valueColumn] === "string" ? row[valueColumn].trim() : "";
    const operator = row?.operator || "equals";
    if (UNARY.includes(operator)) return [String(row.id), said(operator)];
    if (!text) return null;
    return [String(row.id), operator === "equals" ? text : `${said(operator)} ${text}`];
  });
  return Object.fromEntries(named.filter(Boolean));
}

// The words of a step's outputs, by their names: main is named only beside another output (where failed items go to the
// output Error).
export function outputWords(node, type) {
  return { main: t("Items"), error: t("Error"), ...(type?.output_labels || {}), ...caseLabels(node, type) };
}

export const LABEL_MOST = 20;  // letters of a name on the canvas; a longer one is cut and given whole on hover

export function shortLabel(text) {
  const shown = String(text);
  return shown.length > LABEL_MOST ? `${shown.slice(0, LABEL_MOST - 1)}…` : shown;
}

// A step's least height on the canvas (the owner, 9. 12. 2026: a Switch of ten cases had its outputs on top of each
// other): PORT_GAP between its inputs or outputs, as StepNode draws them; the usual height for one or two of them.
export const PORT_GAP = 20;

export function portsHeight(count) {
  return count > 2 ? PORT_GAP * (count + 1) : 0;
}

export function stepHeight(node, type) {
  return Math.max(STEP_SIZE.height, portsHeight(Math.max((type?.inputs || []).length, outputsOf(node, type).length)));
}

// Turn a connection off or on again, by its key (design of the editor, E7): off is
// "disabled": true, on has no such key. False when there is no such connection.
export function switchEdge(graph, key) {
  const edge = graph.definition.edges.find((found) => edgeKey(found) === key);
  if (!edge) return false;
  record(graph);
  if (edge.disabled) delete edge.disabled;
  else edge.disabled = true;
  return true;
}

// Steps turned off, or on again when all of them are off (a step's bar, the bar over the chosen ones; the owner, 4. and
// 7. 12.): a run passes their items on without running them (engine/walk.py). Only true is written. One step of Undo;
// false when there is none. A start is never turned off (review C1 of the bar): `ids` holds none; nor are a package's ends,
// chosen with it.
export function switchSteps(graph, ids) {
  const nodes = graph.definition.nodes.filter((node) => ids.includes(node.id) && !PACKAGE_ENDS.includes(node.type));
  if (!nodes.length) return false;
  const off = nodes.some((node) => !node.settings?.disabled);
  record(graph);
  for (const node of nodes) {
    if (!node.settings) graph.bare.add(node.id);
    if (off) node.settings = { ...node.settings, disabled: true };
    else delete node.settings.disabled;
    if (graph.bare.has(node.id) && !Object.keys(node.settings).length) delete node.settings;
  }
  return true;
}

// A sticky note's sides and the length of its text (plan 62): here, as notes.js imports this module; the server
// checks the same (engine/notes.py).
export const NOTE_SIDES = ["top", "right", "bottom", "left"];
export const MAX_NOTE_TEXT = 1000;
export const MAX_NOTES = 200;  // the server's limit (engine/notes.py)
// A note's text as the server keeps it: no control character but line breaks and tabs (review of plan 62).
export function noteText(text) {
  return String(text).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g, "");
}

// The lowest note id ("n" + a number) the definition does not have yet (plan 62).
export function freeNoteId(definition) {
  const taken = new Set((definition.notes || []).map((note) => note.id));
  for (let number = 1; ; number += 1) {
    if (!taken.has(`n${number}`)) return `n${number}`;
  }
}

// The steps `gone` (a Set) taken out in the change being made, their connections and sticky notes (plan 62) with them.
export function dropSteps(graph, gone) {
  const { definition } = graph;
  definition.nodes = definition.nodes.filter((node) => !gone.has(node.id));
  definition.edges = definition.edges.filter((edge) => !gone.has(edge.from) && !gone.has(edge.to));
  if (definition.notes) definition.notes = definition.notes.filter((note) => !gone.has(note.step));
}

// Remove steps and connections (by their keys), one step of Undo; whether any went. A package's ends go only with all of
// it (plan 38): `packages`, those that go whole.
export function remove(graph, { nodes = [], edges = [], packages = [] }) {
  const stays = (node) => PACKAGE_ENDS.includes(node.type) && node.package && !packages.includes(node.package);
  const gone = new Set(graph.definition.nodes.filter((node) => nodes.includes(node.id) && !stays(node))
    .map((node) => node.id));
  const kept = graph.definition.edges.filter((edge) => !edges.includes(edgeKey(edge)));
  if (!gone.size && kept.length === graph.definition.edges.length) return false;
  record(graph);
  graph.definition.edges = kept;
  dropSteps(graph, gone);
  return true;
}

// Params of a step ({name: value}; several at once: its "Fill in for", plan 64), one step of Undo; false when nothing
// changes.
export function setParams(graph, id, values, types = null) {
  const node = findNode(graph, id);
  const unchanged = ([name, value]) => JSON.stringify(node.params[name]) === JSON.stringify(value);
  if (!node || Object.entries(values).every(unchanged)) return false;
  record(graph);
  for (const [name, value] of Object.entries(values)) node.params[name] = copyOf(value);
  // Fewer of the outputs it counts (Switch's cases; plan 53) or one turned off (Other; plan 74): the connections of
  // those gone go with them.
  const type = types?.[node.type];
  const outputParams = [type?.counted_outputs, ...Object.values(type?.optional_outputs || {})];
  if (Object.keys(values).some((name) => outputParams.includes(name))) dropLostEdges(graph, types);
  return true;
}

// Whether the connection `edge` of `nodes` has both its ends, each once in `kept`: a canvas could neither draw nor
// delete another one, and no save takes it.
export function edgeFits(nodes, types) {
  const ends = new Map(nodes.map((node) => [node.id, types[node.type]
    ? { outputs: new Set(outputsOf(node, types[node.type])), inputs: new Set(types[node.type].inputs) } : null]));
  const kept = new Set();
  return (edge) => {
    const [from, to] = [ends.get(edge?.from), ends.get(edge?.to)];
    if (from === undefined || to === undefined || kept.has(edgeKey(edge))) return false;
    if ((from && !from.outputs.has(edge.output)) || (to && !to.inputs.has(edge.input))) return false;
    kept.add(edgeKey(edge));
    return true;
  };
}

// The connections of outputs their steps do not have (fewer cases; a merge, a draft or a restored version that brought
// them: review of plans 51-54, M7).
function dropLostEdges(graph, types) {
  graph.definition.edges = graph.definition.edges.filter(edgeFits(graph.definition.nodes, types));
}

// One key of a step's `part` ("settings", "credentials"); null takes it away.
function setIn(graph, id, part, key, value) {
  const node = findNode(graph, id);
  const { [key]: before = null, ...rest } = node?.[part] || {};
  if (!node || JSON.stringify(before) === JSON.stringify(value)) return false;
  record(graph);
  node[part] = value === null ? rest : { ...node[part], [key]: copyOf(value) };
  return true;
}

// A setting of how the step runs (settings.on_error, settings.retry; design of runs, B2); null is the default. The
// connections of the output Error go with it.
export function setSetting(graph, id, name, value, types = null) {
  const done = setIn(graph, id, "settings", name, value);
  if (done && name === "on_error" && types) dropLostEdges(graph, types);
  return done;
}

// The credential of a step's slot (plan 21), by its id; null takes it away.
export function setCredential(graph, id, slot, credentialId) {
  return setIn(graph, id, "credentials", slot, credentialId);
}

// The credentials of these slots ({node_id, field}, as a refused save names them) off their steps, in one step of undo.
export function takeOffCredentials(graph, slots) {
  const filled = slots.filter(({ node_id: id, field }) => (findNode(graph, id)?.credentials?.[field] ?? null) !== null);
  if (!filled.length) return false;
  record(graph);
  for (const { node_id: id, field } of filled) delete findNode(graph, id).credentials[field];
  return true;
}

// A step's name: at most 60 characters typed (the owner, 7. 12.: a long one did not fit; the server takes up to 100,
// for older workflows).
const STEP_NAME_LENGTH = 60;

// Every expression that reads the step reads it under its new name (stepNames.js), in the same step of undo.
export function rename(graph, id, name) {
  const node = findNode(graph, id);
  const wanted = nameOf(name, STEP_NAME_LENGTH);
  if (!node || !wanted || wanted === node.name) return false;
  record(graph);
  const names = new Map([[node.name, uniqueName(graph, wanted, id)]]);
  node.name = names.get(node.name);
  for (const one of graph.definition.nodes) one.params = paramsRenamed(one, names);
  return true;
}

// Put a whole definition in place of the current one, as one step of undo (a merge, E6); `base`: the version it stands
// on, when it is another one.
export function replace(graph, definition, types = null, base = graph.base) {
  record(graph);
  graph.definition = clean(definition);
  graph.base = base;
  if (types) dropLostEdges(graph, types);
}

// Undo and Redo take the version with the content: a merge undone and saved went over the colleague's version without a
// word (audit of 24. 12. 2026).
function step(graph, from, to) {
  if (!from.length) return false;
  to.push(now(graph));
  const { content, base } = from.pop();
  Object.assign(graph, { definition: parseExact(content), base });
  return true;
}

export function undo(graph) {
  return step(graph, graph.past, graph.future);
}

export function redo(graph) {
  return step(graph, graph.future, graph.past);
}

export function isDirty(graph) {
  return now(graph).content !== graph.saved;
}

// All that was made on the version `before` stands on `number`, the steps of Undo too.
export function standOn(graph, number, before = graph.base) {
  for (const one of [graph, ...graph.past, ...graph.future]) if (one.base === before) one.base = number;
}

// `sent` (now() as the save went) is the version `number`: what was changed since is not saved.
export function markSaved(graph, sent = now(graph), number = graph.base) {
  graph.saved = sent.content;
  standOn(graph, number, sent.base);
}

// What is saved is `definition` now: the newest version, read or taken over from somebody else.
export function savedIs(graph, definition) {
  graph.saved = JSON.stringify(clean(definition));
}

export function savedDefinition(graph) {
  return parseExact(graph.saved);
}

// The steps right before and after a step in the flow (the owner, 7. 12.: back and forward in a step's window), each
// once, the topmost first (then the leftmost), a loop's way back left out: {before: [{id, name}], after: [{id, name}]}.
export function neighbours(definition, id) {
  const byId = new Map((definition?.nodes || []).map((node) => [node.id, node]));
  const listed = (ids) => [...new Set(ids)].filter((one) => one !== id && byId.has(one))
    .map((one) => byId.get(one))
    .sort((a, b) => a.position[1] - b.position[1] || a.position[0] - b.position[0])
    .map((node) => ({ id: node.id, name: node.name }));
  const edges = byId.has(id) ? (definition.edges || []).filter((edge) => !isBack({ definition }, edge)) : [];
  return { before: listed(edges.filter((edge) => edge.to === id).map((edge) => edge.from)),
    after: listed(edges.filter((edge) => edge.from === id).map((edge) => edge.to)) };
}
