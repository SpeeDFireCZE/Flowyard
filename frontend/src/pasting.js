// SPDX-License-Identifier: AGPL-3.0-or-later
// Copy and paste of steps (TODO, 3. 12.), and steps from a file and to one (plan 78). The steps chosen go to the
// clipboard as text: {flowyard: "steps", origin, nodes, edges, notes} with the connections between them only. Put in,
// they get new ids and names of their own, and those among them that read one another by its name read the copy; one step
// of Undo. What this workflow cannot hold as it is (another start's path, a connection of an output that is not there, a
// field this Flowyard does not know) is put right or left out, and told.
import { LIMITS, MAX_NOTES, MAX_NOTE_TEXT, NOTE_SIDES, PACKAGE_ENDS, STEP_SIZE, TOO_MANY, aside, defaultOf, edgeFits, findNode,
  freeNoteId, nameOf, newId, noteText, record, roomFor, uniqueName } from "./graph.js";
import { copyOf, parseExact } from "./exact.js";
import { foldedPath } from "./settings/webhook.js";
import { paramsRenamed } from "./stepNames.js";
import { upgradeNode } from "./stepVersions.js";

const COPY_MARK = "steps";
const NOTHING = "There is no step to put in.";
const UNREADABLE = "These steps cannot be read.";
const UNKNOWN_STEPS = "This Flowyard does not know these steps: {types}"; // the import's (workflow_files.py)
// The starts with a path, and those that share one (workflow_versions.PATH_KINDS)
const PATHS = { webhookTrigger: "webhook", jiraTrigger: "webhook", formTrigger: "form" };
const MAX_PATH = 200;
const OF_AN_INSTANCE = ["workflow", "people"]; // params that name what another instance does not have (NAMING_KINDS)

const plain = (value) => (value !== null && typeof value === "object" && !Array.isArray(value) ? value : {});

// `origin`: the instance's address.
export function copySteps(graph, ids, origin = "") {
  const chosen = new Set(ids);
  const nodes = graph.definition.nodes.filter((node) => chosen.has(node.id));
  const edges = graph.definition.edges.filter((edge) => chosen.has(edge.from) && chosen.has(edge.to));
  const notes = (graph.definition.notes || []).filter((note) => chosen.has(note.step));  // plan 62
  return { flowyard: COPY_MARK, origin, nodes, edges, notes };
}

// The chosen steps as a definition of their own, for Export → the chosen steps: their connections and notes, no
// package (its ends are not taken, as in a paste); null when none is chosen.
export function chosenDefinition(graph, ids) {
  const found = copySteps(graph, ids);
  const nodes = found.nodes.filter((node) => !PACKAGE_ENDS.includes(node.type))
    .map(({ package: _package, ...node }) => node);
  if (!nodes.length) return null;
  const kept = new Set(nodes.map((node) => node.id));
  return { engine_version: graph.definition.engine_version, nodes, settings: {},
    edges: found.edges.filter((edge) => kept.has(edge.from) && kept.has(edge.to)),
    notes: found.notes.filter((note) => kept.has(note.step)) };
}

// The copied steps a text holds; null for any other text.
export function copiedIn(text) {
  if (!text.includes(COPY_MARK)) return null;
  try {
    const found = parseExact(text);
    return found?.flowyard === COPY_MARK ? found : null;
  } catch {
    return null;
  }
}

// What there is to put in of a copy or a file's definition: {nodes, edges, notes}, or {problem: [sentence, values]}. A
// text may be anybody's: "constructor" is no type of step.
export function readSteps(found, types) {
  const nodes = Array.isArray(found?.nodes) ? found.nodes.filter((node) => !PACKAGE_ENDS.includes(node?.type)) : null;
  if (!nodes || !Array.isArray(found.edges)) return { problem: [UNREADABLE] };
  if (!nodes.length) return { problem: [NOTHING] };
  const readable = nodes.every((node) => typeof node?.id === "string" && typeof node.name === "string"
    && typeof node.type === "string" && Array.isArray(node.position) && node.position.length === 2
    && node.position.every(Number.isFinite));
  if (!readable || new Set(nodes.map((node) => node.id)).size !== nodes.length) return { problem: [UNREADABLE] };
  const unknown = [...new Set(nodes.map((node) => node.type))].filter((type) => !Object.hasOwn(types, type));
  if (unknown.length) return { problem: [UNKNOWN_STEPS, { types: unknown.slice(0, 5).join(", ").slice(0, 200) }] };
  return { origin: found.origin, nodes, edges: found.edges, notes: Array.isArray(found.notes) ? found.notes : [] };
}

// `path` when no other start has it, else with the first number free ("orders-2").
function pathOfItsOwn(taken, path) {
  const base = path.trim().replace(/^\/+|\/+$/g, "").replace(/-[1-9]\d?$/, "");
  let free = path;
  for (let number = 2; taken.has(foldedPath(free)); number += 1) {
    free = `${base.slice(0, MAX_PATH - `-${number}`.length)}-${number}`;
  }
  return free;
}

// The step `node` as it is put in: its known fields only; another instance's credentials, people and workflows out.
function madeOf(node, type, own, done) {
  const { type_version: version, params, settings, credentials } = upgradeNode(node);
  const known = new Map(type.params.map((param) => [param.name, param]));
  const kept = Object.entries(plain(params)).filter(([name]) => known.has(name));
  done.left += Object.keys(plain(params)).length - kept.length;
  const copy = { id: newId(), name: node.name, type: node.type, type_version: version ?? 1, position: node.position,
    params: copyOf(Object.fromEntries(kept)), settings: copyOf(plain(settings)),
    credentials: {} };
  if (own) {
    const slots = (type.credentials || []).map((slot) => slot.name);
    copy.credentials = Object.fromEntries(Object.entries(plain(credentials)).filter(([slot]) => slots.includes(slot)));
    return copy;
  }
  for (const [name, param] of known) {
    if (OF_AN_INSTANCE.includes(param.kind) && name in copy.params) copy.params[name] = defaultOf(param);
  }
  return copy;
}

// A start's action on failure: the step it runs, copied too or in the workflow; a workflow of the same instance only.
function actionOf(action, own, ids, graph) {
  if (action?.run === "step") {
    const node = ids.get(action.node) ?? (findNode(graph, action.node) ? action.node : null);
    return node === null ? null : { ...action, node };
  }
  if (action?.run === "workflow" && !own) return null;
  const { set_by: _chooser, ...made } = plain(action);  // who chose it is the server's to say
  return made;
}

// Put `found` (readSteps) into the workflow: {ids, paths, left} - the new steps, the starts that got another path
// ([{name, path}]) and how many connections and fields were left out - or {problem}. `origin`: this instance's address;
// steps from another one come without credentials (review of 3. 12., 7), and so does a file. `at` ({x, y}, the
// canvas's): centred there (the owner, 7. 12.: where the mouse is, else the middle of what is seen); without it where
// they were copied from. Always aside of a step that lies there.
export function putIn(graph, found, types, { origin = null, at = null } = {}) {
  if (!roomFor(graph, found.nodes.length, found.edges.length)) return { problem: [TOO_MANY, LIMITS] };
  const own = origin !== null && found.origin === origin;
  const done = { ids: [], paths: [], left: 0 };
  record(graph);
  const xs = found.nodes.map((node) => node.position[0]);
  const ys = found.nodes.map((node) => node.position[1]);
  const shift = at ? [at.x - (Math.min(...xs) + Math.max(...xs) + STEP_SIZE.width) / 2,
    at.y - (Math.min(...ys) + Math.max(...ys) + STEP_SIZE.height) / 2] : [0, 0];
  const places = found.nodes.map((node) => [node.position[0] + shift[0], node.position[1] + shift[1]]);
  const by = aside(graph, places);
  const copies = found.nodes.map((node) => madeOf(node, types[node.type], own, done));
  const ids = new Map(found.nodes.map((node, index) => [node.id, copies[index].id]));
  const names = new Map();
  const taken = { webhook: new Set(), form: new Set() };
  for (const node of graph.definition.nodes) {
    if (node.type in PATHS) taken[PATHS[node.type]].add(foldedPath(node.params?.path));
  }
  copies.forEach((copy, index) => {
    copy.name = uniqueName(graph, nameOf(copy.name) || types[copy.type].label);
    names.set(found.nodes[index].name, copy.name);
    copy.position = places[index].map((value) => Math.round(value + by));
    if (copy.type in PATHS && typeof copy.params.path === "string" && copy.params.path) {
      const path = pathOfItsOwn(taken[PATHS[copy.type]], copy.params.path);
      if (path !== copy.params.path) done.paths.push({ name: copy.name, path });
      copy.params.path = path;
      taken[PATHS[copy.type]].add(foldedPath(path));
    }
    if (copy.type === "runPackage" && !(graph.definition.packages || []).some((one) => one.id === copy.params.package)) {
      copy.params.package = "";  // a package of another workflow: chosen again
    }
    if (copy.settings.on_failure) {
      const action = actionOf(copy.settings.on_failure, own, ids, graph);
      if (action) copy.settings.on_failure = action;
      else delete copy.settings.on_failure;
    }
    graph.definition.nodes.push(copy);
    done.ids.push(copy.id);
  });
  for (const copy of copies) copy.params = paramsRenamed(copy, names);
  const fits = edgeFits(copies, types);
  for (const edge of found.edges) {
    if (!ids.has(edge?.from) || !ids.has(edge?.to)) continue;  // of a package's end, which no copy takes
    const copy = { from: ids.get(edge.from), output: edge.output, to: ids.get(edge.to), input: edge.input };
    if (edge.disabled === true) copy.disabled = true;
    if (fits(copy)) graph.definition.edges.push(copy);
    else done.left += 1;
  }
  const notes = found.notes.filter((note) => ids.has(note?.step) && typeof note.text === "string"
    && NOTE_SIDES.includes(note.side));  // stuck to the copied steps (plan 62)
  const room = Math.max(0, MAX_NOTES - (graph.definition.notes || []).length);
  done.left += Math.max(0, notes.length - room);
  for (const note of notes.slice(0, room)) {
    graph.definition.notes = [...(graph.definition.notes || []), { id: freeNoteId(graph.definition),
      text: noteText(note.text).slice(0, MAX_NOTE_TEXT), step: ids.get(note.step), side: note.side }];
  }
  return done;
}
