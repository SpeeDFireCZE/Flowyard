// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's graph (design of the editor, E2): the definition being edited (the format of
// design 0.1, 6.4), the changes the reader makes to it, undo and redo, and whether it differs from
// what was last saved. Pure JavaScript: the canvas only draws it and reports what was done.

import { upgradeNode } from "./stepVersions.js";

const HISTORY = 200; // undo steps kept
// A package's ends (plan 38): they come and go only with their package
export const PACKAGE_ENDS = ["packageInput", "packageOutput"];
// A step's box on the canvas, about (before the canvas measures it): a package's frame, Tidy up and a paste use it
export const STEP_SIZE = { width: 220, height: 72 };

function snapshot(graph) {
  return JSON.stringify(graph.definition);
}

// A change begins: what was, for Undo (packages.js makes its changes with it too).
export function record(graph) {
  graph.past.push(snapshot(graph));
  if (graph.past.length > HISTORY) graph.past.shift();
  graph.future = [];
}

// A copy of a definition as the editor keeps it: lists always there, and a connection that is on
// has no "disabled" (only true is written, so off and on again is no change; review of plan 10, M5).
function clean(definition) {
  const copy = JSON.parse(JSON.stringify(definition));
  copy.nodes = copy.nodes || [];
  copy.edges = copy.edges || [];
  for (const edge of copy.edges) {
    if (edge.disabled !== true) delete edge.disabled;
  }
  for (const node of copy.nodes) {  // a step turned off the same way (the owner, 4. 12.)
    if (node.settings && node.settings.disabled !== true) delete node.settings.disabled;
  }
  return copy;
}

// A Webhook saved with plan 28's switch Require a token reads as Caller proves itself: Token (plan 40).
function upgraded(definition) {
  // steps of version 1 in version 2 (plan 66): a draft kept from before the update, a run's copy
  if (Array.isArray(definition.nodes)) definition.nodes = definition.nodes.map(upgradeNode);
  for (const node of definition.nodes || []) {
    if (node.type === "webhookTrigger" && node.params && "require_token" in node.params) {
      if (!node.params.auth) node.params.auth = node.params.require_token === true ? "token" : "none";
      delete node.params.require_token;
    }
  }
  return definition;
}

export function createGraph(definition) {
  const copy = upgraded(clean(definition));
  const graph = { definition: copy, past: [], future: [], saved: "" };
  graph.saved = snapshot(graph);
  return graph;
}

export function toDefinition(graph) {
  return graph.definition;
}

export function edgeKey(edge) {
  return `${edge.from}:${edge.output}->${edge.to}:${edge.input}`;
}

export function findNode(graph, id) {
  return graph.definition.nodes.find((node) => node.id === id);
}

// A name no other step has (names are unique, design 0.1, 6.4): the label, then "label 2", ...
export function uniqueName(graph, label, except = null) {
  const taken = new Set(graph.definition.nodes.filter((node) => node.id !== except)
    .map((node) => node.name.trim().toLowerCase()));
  if (!taken.has(label.trim().toLowerCase())) return label;
  for (let number = 2; ; number += 1) {
    const name = `${label} ${number}`;
    if (!taken.has(name.toLowerCase())) return name;
  }
}

function newId() {
  return globalThis.crypto.randomUUID();
}

// `link`: the connection let go on the canvas that the step is added from (the owner, 30. 11.), its step,
// handle and side ("source": an output, the new step comes after it; "target": an input, it comes before);
// connected when it may be, in the same step of undo as the step.
export function addNode(graph, type, position, link = null, types = null) {
  record(graph);
  const params = {};
  for (const param of type.params) {
    params[param.name] = param.default === undefined ? null : JSON.parse(JSON.stringify(param.default));
  }
  const node = {
    id: newId(), name: uniqueName(graph, type.label), type: type.type, type_version: type.type_version ?? 1,
    position: [Math.round(position.x), Math.round(position.y)], params, credentials: {}, settings: {},
  };
  graph.definition.nodes.push(node);
  if (link && types) {
    const edge = link.side === "target"
      ? { from: node.id, output: type.outputs[0], to: link.node, input: link.handle || "main" }
      : { from: link.node, output: link.handle || "main", to: node.id, input: type.inputs[0] };
    if (edge.output && edge.input && allowed(graph, edge, types)) graph.definition.edges.push(edge);
  }
  return node;
}

export function moveNode(graph, id, position) {
  const node = findNode(graph, id);
  const to = [Math.round(position.x), Math.round(position.y)];
  if (!node || (node.position[0] === to[0] && node.position[1] === to[1])) return false;
  record(graph);
  node.position = to;
  return true;
}

// Many steps moved at once ({id: [x, y]}), one change of the editor (one Undo; Tidy up, plan 16).
export function moveAll(graph, positions) {
  const moves = graph.definition.nodes.filter((node) => positions[node.id]
    && (node.position[0] !== positions[node.id][0] || node.position[1] !== positions[node.id][1]));
  if (!moves.length) return false;
  record(graph);
  for (const node of moves) node.position = [Math.round(positions[node.id][0]), Math.round(positions[node.id][1])];
  return true;
}

// Whether the connections lead from one step to another, the ways back into loops left out (review of
// plan 20, I3: a join inside a loop's batch went round through the way back and was refused).
function reaches(graph, start, goal) {
  const seen = new Set([start]);
  const waiting = [start];
  while (waiting.length) {
    const current = waiting.pop();
    if (current === goal) return true;
    for (const edge of graph.definition.edges) {
      if (edge.from === current && !seen.has(edge.to) && !isBack(graph, edge)) {
        seen.add(edge.to);
        waiting.push(edge.to);
      }
    }
  }
  return false;
}

// A way back into a loop (plan 20): the only connection that may close a circle.
export function isBack(graph, edge) {
  return edge.input === "back" && findNode(graph, edge.to)?.type === "loop";
}

// The steps of the batch of the loop `loop`: reached from its output batch, never through it, along the
// connections but the ways back.
function batchOf(graph, loop) {
  const forward = graph.definition.edges.filter((edge) => !isBack(graph, edge));
  const seen = new Set();
  const waiting = forward.filter((edge) => edge.from === loop && edge.output === "batch").map((edge) => edge.to);
  while (waiting.length) {
    const current = waiting.pop();
    if (current === loop || seen.has(current)) continue;
    seen.add(current);
    for (const edge of forward) if (edge.from === current) waiting.push(edge.to);
  }
  return seen;
}

// Whether a way back from `step` may go into `loop`: a step of its batch, but not of a loop inside it
// (review of plan 20, I2: that one runs for each of the inner batches), as the server's check says.
function inBatch(graph, loop, step) {
  const inside = batchOf(graph, loop);
  if (!inside.has(step)) return false;
  return ![...inside].some((other) => findNode(graph, other)?.type === "loop" && batchOf(graph, other).has(step));
}

// A connection from an output of one step to an input of another; false when the steps or the
// output or input do not exist, when it is the same step, when the connection exists already, or
// when it would close a circle.
export function connect(graph, from, output, to, input, types) {
  const edge = { from, output, to, input };
  if (!allowed(graph, edge, types)) return false;
  record(graph);
  graph.definition.edges.push(edge);
  return true;
}

// The outputs a step has (plan 53): of a type whose choice counts its numbered outputs (Switch's cases), those
// up to the count and the others; as the server's NodeType.outputs_of, a value that is no number counts as the default.
// An optional output (plan 74: Switch's Other) is gone while its switch param is false.
export function outputsOf(node, type) {
  const optional = type?.optional_outputs || {};
  return countedOutputs(node, type).filter((name) => !(name in optional) || node?.params?.[optional[name]] !== false);
}

function countedOutputs(node, type) {
  if (!type?.counted_outputs) return type?.outputs || [];
  const counted = (type.params || []).find((param) => param.name === type.counted_outputs);
  const value = node?.params?.[type.counted_outputs];
  if (counted?.kind === "rows") {  // rows with ids (plan 66: Switch's cases): their ids, then the step's own outputs
    const rows = Array.isArray(value) ? value : counted.default || [];
    const ids = rows.map((row) => String(row?.id ?? "")).filter((id) => /^[1-9]\d{0,3}$/.test(id));  // param_rows
    return [...new Set(ids), ...type.outputs];
  }
  const fallback = Number(counted?.default);
  const count = typeof value === "string" && /^\d+$/.test(value) ? Number(value) : fallback;
  return type.outputs.filter((name) => !/^\d+$/.test(name) || Number(name) <= count);
}

const UNARY = ["is_empty", "is_not_empty"];  // conditions that need no value (steps.UNARY; plan 76)

// The names of a step's outputs on the canvas from its rows (the owner, 9. 12. 2026: a Switch's case "auto" names its
// output auto, not 1), {id: text}; none when the step says its numbers (params.labels), or for an empty case.
// A case of another condition than equals is named by its condition and value ("does not contain auto"), one that
// needs no value by its condition ("is empty"); plan 76.
export function caseLabels(node, type) {
  const counted = (type?.params || []).find((param) => param.name === type?.counted_outputs);
  if (counted?.kind !== "rows" || node?.params?.labels === "number") return {};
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

// Whether a connection may be made: an output to an input of two steps, once, never closing a circle.
function allowed(graph, edge, types) {
  const { from, output, to, input } = edge;
  const source = findNode(graph, from);
  const target = findNode(graph, to);
  if (!source || !target || from === to) return false;
  const sourceType = types[source.type];
  const targetType = types[target.type];
  if (!sourceType || !targetType || !outputsOf(source, sourceType).includes(output) || !targetType.inputs.includes(input)) {
    return false;
  }
  if (graph.definition.edges.some((found) => edgeKey(found) === edgeKey(edge))) return false;
  if (isBack(graph, edge)) return inBatch(graph, to, from); // a way back comes from the loop's batch (plan 20)
  return !reaches(graph, to, from); // it would close a circle: only a way back into a loop may (plan 20)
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

// A step turned off, or on again (the owner, 4. 12.): a run passes its items on without running it
// (engine/walk.py). Only true is written. False when there is no such step.
export function switchStep(graph, id) {
  const node = graph.definition.nodes.find((found) => found.id === id);
  if (!node) return false;
  record(graph);
  graph.bare = graph.bare || new Set(); // steps that came without settings: on again, as they came (review M4)
  if (!node.settings) graph.bare.add(id);
  node.settings = node.settings || {};
  if (node.settings.disabled) delete node.settings.disabled;
  else node.settings.disabled = true;
  if (graph.bare.has(id) && !Object.keys(node.settings).length) delete node.settings;
  return true;
}

// Several chosen steps turned off, or on when all of them are off (the bar over a choice; the owner, 7. 12.); one
// step of Undo. A start step is never turned off (review C1 of the bar): `ids` holds none.
export function switchSteps(graph, ids) {
  const nodes = graph.definition.nodes.filter((node) => ids.includes(node.id));
  if (!nodes.length) return false;
  const off = nodes.some((node) => !node.settings?.disabled);
  record(graph);
  for (const node of nodes) {
    if (off) node.settings = { ...(node.settings || {}), disabled: true };
    else if (node.settings) delete node.settings.disabled;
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
// The notes of the steps `gone` go with them, in the change being made (remove; packages.js dropSteps).
export function dropNotesOf(graph, gone) {
  if (graph.definition.notes) graph.definition.notes = graph.definition.notes.filter((note) => !gone.has(note.step));
}

// The lowest note id ("n" + a number) the definition does not have yet (plan 62).
export function freeNoteId(definition) {
  const taken = new Set((definition.notes || []).map((note) => note.id));
  for (let number = 1; ; number += 1) {
    if (!taken.has(`n${number}`)) return `n${number}`;
  }
}

// Remove steps (with their connections) and connections by their keys.
export function remove(graph, { nodes = [], edges = [] }) {
  // a package's ends go only with Unpack (plan 38)
  const ends = new Set(graph.definition.nodes.filter((node) => node.package && PACKAGE_ENDS.includes(node.type))
    .map((node) => node.id));
  const gone = new Set(nodes.filter((id) => !ends.has(id)));
  const cut = new Set(edges);
  const keep = graph.definition.edges.filter((edge) => !gone.has(edge.from) && !gone.has(edge.to)
    && !cut.has(edgeKey(edge)));
  if (!gone.size && keep.length === graph.definition.edges.length) return false;
  record(graph);
  graph.definition.nodes = graph.definition.nodes.filter((node) => !gone.has(node.id));
  graph.definition.edges = keep;
  dropNotesOf(graph, gone);  // a step's notes go with it, in the same change (plan 62)
  return true;
}

// Several params at once (plan 64: a step's "Fill in for"), one step of Undo; false when nothing changes.
export function setParams(graph, id, values, types = null) {
  const node = findNode(graph, id);
  const unchanged = ([name, value]) => JSON.stringify(node.params[name]) === JSON.stringify(value);
  if (!node || Object.entries(values).every(unchanged)) return false;
  record(graph);
  for (const [name, value] of Object.entries(values)) node.params[name] = JSON.parse(JSON.stringify(value));
  // Fewer of the outputs it counts (Switch's cases; plan 53) or one turned off (Other; plan 74): the connections of
  // those gone go with them.
  const type = types?.[node.type];
  const outputParams = [type?.counted_outputs, ...Object.values(type?.optional_outputs || {})];
  if (Object.keys(values).some((name) => outputParams.includes(name))) dropLostEdges(graph, types);
  return true;
}

export function setParam(graph, id, name, value, types = null) {
  return setParams(graph, id, { [name]: value }, types);
}

// The connections from outputs their steps do not have (fewer cases; a merge or a restored version that brought
// them: review of plans 51-54, M7): the canvas could neither draw nor delete them.
function dropLostEdges(graph, types) {
  const outputs = new Map(graph.definition.nodes.filter((node) => types[node.type])
    .map((node) => [node.id, new Set(outputsOf(node, types[node.type]))]));
  graph.definition.edges = graph.definition.edges.filter((edge) => !outputs.has(edge.from)
    || outputs.get(edge.from).has(edge.output));
}

// A setting of how the step runs (settings.on_error, settings.retry; design of runs, B2); null takes
// it away (the default).
export function setSetting(graph, id, name, value) {
  const node = findNode(graph, id);
  const settings = node?.settings || {};
  if (!node || JSON.stringify(settings[name] ?? null) === JSON.stringify(value ?? null)) return false;
  record(graph);
  node.settings = { ...settings };
  if (value === null || value === undefined) delete node.settings[name];
  else node.settings[name] = JSON.parse(JSON.stringify(value));
  return true;
}

// The credential of a step's slot (plan 21), by its id; null takes it away.
export function setCredential(graph, id, slot, credentialId) {
  const node = findNode(graph, id);
  const chosen = node?.credentials || {};
  if (!node || (chosen[slot] ?? null) === (credentialId ?? null)) return false;
  record(graph);
  node.credentials = { ...chosen };
  if (credentialId === null || credentialId === undefined) delete node.credentials[slot];
  else node.credentials[slot] = credentialId;
  return true;
}

// A step's name: at most 60 characters typed (the owner, 7. 12.: a long one did not fit; the server takes up to 100,
// for older workflows).
export const STEP_NAME_LENGTH = 60;

export function rename(graph, id, name) {
  const node = findNode(graph, id);
  const wanted = name.trim().slice(0, STEP_NAME_LENGTH).trim();
  if (!node || !wanted || wanted === node.name) return false;
  record(graph);
  node.name = uniqueName(graph, wanted, id);
  return true;
}

// Put a whole definition in place of the current one, as one step of undo (a merge, E6).
export function replace(graph, definition, types = null) {
  record(graph);
  graph.definition = clean(definition);
  if (types) dropLostEdges(graph, types);
}

export function undo(graph) {
  if (!graph.past.length) return false;
  graph.future.push(snapshot(graph));
  graph.definition = JSON.parse(graph.past.pop());
  return true;
}

export function redo(graph) {
  if (!graph.future.length) return false;
  graph.past.push(snapshot(graph));
  graph.definition = JSON.parse(graph.future.pop());
  return true;
}

export function isDirty(graph) {
  return snapshot(graph) !== graph.saved;
}

export function markSaved(graph) {
  graph.saved = snapshot(graph);
}

// --- copy and paste (TODO, 3. 12.) ------------------------------------------------------------------------
// The steps chosen go to the clipboard as text: {flowyard: "steps", nodes, edges} with the connections between
// them only. A paste gives them new ids and names of their own, moved aside by PASTE_OFFSET, as one step of undo;
// a Webhook gets a path of its own; text that is no such copy, or holds a step the editor does not know, is none.
const COPY_MARK = "steps";
const PASTE_OFFSET = 40;
const MAX_PASTED = 200;
const MAX_PASTED_EDGES = 1000;

// `origin`: the instance's address; a paste elsewhere leaves the credentials out (their ids are another
// instance's; review of 3. 12., 7).
export function copySteps(graph, ids, origin = "") {
  const chosen = new Set(ids);
  const nodes = graph.definition.nodes.filter((node) => chosen.has(node.id));
  if (!nodes.length) return null;
  const edges = graph.definition.edges.filter((edge) => chosen.has(edge.from) && chosen.has(edge.to));
  const notes = (graph.definition.notes || []).filter((note) => chosen.has(note.step));  // plan 62
  return JSON.stringify({ flowyard: COPY_MARK, origin, nodes, edges, notes });
}

function readCopy(text, types) {
  let found;
  try {
    found = JSON.parse(text);
  } catch {
    return null;
  }
  if (!found || found.flowyard !== COPY_MARK || !Array.isArray(found.nodes) || !Array.isArray(found.edges)
      || !found.nodes.length || found.nodes.length > MAX_PASTED || found.edges.length > MAX_PASTED_EDGES) return null;
  if (new Set(found.nodes.map((node) => node?.id)).size !== found.nodes.length) return null; // one id twice
  const known = found.nodes.every((node) => node && typeof node.id === "string" && typeof node.name === "string"
    && types[node.type] && Array.isArray(node.position) && node.position.length === 2
    && node.position.every((value) => Number.isFinite(value)));
  return known ? found : null;
}

function pathOfItsOwn(graph, path, type) {
  const taken = new Set(graph.definition.nodes.filter((node) => node.type === type)
    .map((node) => String(node.params?.path || "").toLowerCase()));
  const base = String(path || "").replace(/-\d+$/, "");
  for (let number = 2; ; number += 1) {
    const candidate = `${base}-${number}`;
    if (!taken.has(candidate.toLowerCase())) return candidate;
  }
}

// `at` ({x, y}, the canvas's): the pasted steps centred there (the owner, 7. 12.: where the mouse is, else the middle of
// what is seen); without it, a little off where they were copied from.
export function pasteSteps(graph, text, types, origin = "", at = null) {
  const found = readCopy(text, types);
  if (!found) return [];
  record(graph);
  const pasted = found.nodes.filter((one) => !PACKAGE_ENDS.includes(one.type));
  let shift = [PASTE_OFFSET, PASTE_OFFSET];
  if (at && pasted.length) {
    const xs = pasted.map((node) => node.position[0]);
    const ys = pasted.map((node) => node.position[1]);
    const middle = [(Math.min(...xs) + Math.max(...xs) + STEP_SIZE.width) / 2,
      (Math.min(...ys) + Math.max(...ys) + STEP_SIZE.height) / 2];
    shift = [at.x - middle[0], at.y - middle[1]];
  }
  const ids = new Map(pasted.map((node) => [node.id, newId()]));
  const added = [];
  for (const node of pasted) {
    const copy = upgradeNode(JSON.parse(JSON.stringify(node)));  // from an editor of before (plan 66)
    delete copy.package;  // a pasted step joins no package (its ends are not pasted; plan 38)
    copy.id = ids.get(node.id);
    copy.name = uniqueName(graph, node.name);
    copy.position = [Math.round(node.position[0] + shift[0]), Math.round(node.position[1] + shift[1])];
    copy.params = copy.params || {};
    copy.credentials = found.origin === origin ? copy.credentials || {} : {};
    copy.settings = copy.settings || {};
    // a Webhook's or a Form start's path of its own (review of plan 29, 2)
    if (["webhookTrigger", "formTrigger"].includes(copy.type) && copy.params.path) {
      copy.params.path = pathOfItsOwn(graph, copy.params.path, copy.type);
    }
    const action = copy.settings.on_failure;
    if (action && ids.has(action.node)) copy.settings.on_failure = { ...action, node: ids.get(action.node) };
    graph.definition.nodes.push(copy);
    added.push(copy.id);
  }
  for (const edge of found.edges) {
    if (ids.has(edge.from) && ids.has(edge.to)) {
      const copy = { from: ids.get(edge.from), output: edge.output, to: ids.get(edge.to), input: edge.input };
      if (edge.disabled === true) copy.disabled = true;
      graph.definition.edges.push(copy);
    }
  }
  // the notes of the copied steps, stuck to the pasted ones (plan 62)
  for (const note of Array.isArray(found.notes) ? found.notes : []) {
    if (!note || !ids.has(note.step) || typeof note.text !== "string" || !NOTE_SIDES.includes(note.side)) continue;
    if ((graph.definition.notes || []).length >= MAX_NOTES) break;  // the server's limit (review of plan 62)
    graph.definition.notes = [...(graph.definition.notes || []), { id: freeNoteId(graph.definition),
      text: noteText(note.text).slice(0, MAX_NOTE_TEXT), step: ids.get(note.step), side: note.side }];
  }
  return added;
}

// Steps from a file and to one (plan 78; the owner, 11. 12.: never a credential, in or out).
const FILE_ORIGIN = "file";  // never an editor's own origin: a file's steps come without credentials

// The chosen steps as a definition of their own, for Export → the chosen steps: their connections and notes, no
// package (its ends are not taken, as in a paste); null when none is chosen.
export function chosenDefinition(graph, ids) {
  const found = JSON.parse(copySteps(graph, ids) || "null");
  if (!found) return null;
  const nodes = found.nodes.filter((node) => !PACKAGE_ENDS.includes(node.type))
    .map(({ package: _package, ...node }) => node);
  const kept = new Set(nodes.map((node) => node.id));
  return { engine_version: graph.definition.engine_version, nodes, settings: {},
    edges: found.edges.filter((edge) => kept.has(edge.from) && kept.has(edge.to)),
    notes: found.notes.filter((note) => kept.has(note.step)) };
}

// A file's steps (a workflow's file or one of steps) pasted where `at` aims, as copied ones: new ids and names,
// their connections and notes, one undo, no credential; [] when there is none to paste.
export function pasteDefinition(graph, definition, types, at = null) {
  const text = JSON.stringify({ flowyard: COPY_MARK, origin: "", nodes: definition?.nodes || [],
    edges: definition?.edges || [], notes: definition?.notes || [] });
  return pasteSteps(graph, text, types, FILE_ORIGIN, at);
}

// The steps right before and after a step in the flow (the owner, 7. 12.: back and forward in a step's window), each
// once, the topmost first (then the leftmost): {before: [{id, name}], after: [{id, name}]}.
export function neighbours(definition, id) {
  const byId = new Map((definition?.nodes || []).map((node) => [node.id, node]));
  const listed = (ids) => [...new Set(ids)].filter((one) => one !== id && byId.has(one))
    .map((one) => byId.get(one))
    .sort((a, b) => a.position[1] - b.position[1] || a.position[0] - b.position[0])
    .map((node) => ({ id: node.id, name: node.name }));
  const edges = byId.has(id) ? definition.edges || [] : [];
  return { before: listed(edges.filter((edge) => edge.to === id).map((edge) => edge.from)),
    after: listed(edges.filter((edge) => edge.from === id).map((edge) => edge.to)) };
}
