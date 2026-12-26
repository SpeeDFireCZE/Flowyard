// SPDX-License-Identifier: AGPL-3.0-or-later
// A newer version of a custom step, offered in the editor (plan 60; the owner, 7. 12.: installing one switches no
// workflow, a workflow that uses an older one offers the update). Update puts the newer version in the editor's
// content, its fields carried by name, and says what did not go along; it is saved and deployed as any change.
import { defaultOf, findNode, record } from "./graph.js";

const PREFIX = "custom:";
const KEY = "flowyard.custom-updates.";

function parts(typeName) {
  if (!String(typeName).startsWith(PREFIX)) return null;
  const at = typeName.lastIndexOf("@");
  if (at < 0) return null;
  const version = typeName.slice(at + 1).split(".").map(Number);
  return { id: typeName.slice(PREFIX.length, at), version };
}

// The version a type's name ends with, as it is written ("custom:acme.cloudflare@1.2.0": "1.2.0").
function versionText(typeName) {
  return typeName.slice(typeName.lastIndexOf("@") + 1);
}

function newer(a, b) {
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) {
    if ((a[index] || 0) !== (b[index] || 0)) return (a[index] || 0) > (b[index] || 0);
  }
  return false;
}

// The newest installed type of the same custom step with a higher version than `typeName`, or null.
export function newerOf(typeName, types) {
  const used = parts(typeName);
  if (!used) return null;
  let best = null;
  for (const name of Object.keys(types)) {
    const other = parts(name);
    if (other && other.id === used.id && newer(other.version, (best ? parts(best) : used).version)) best = name;
  }
  return best;
}

// What may be updated in the flow: [{from, to, name, type, nodeIds}], one by step and version.
export function offers(graph, types) {
  const found = new Map();
  for (const node of graph.definition.nodes) {
    const to = newerOf(node.type, types);
    if (!to) continue;
    const key = `${node.type}>${to}`;
    if (!found.has(key)) {
      found.set(key, { from: versionText(node.type), to: versionText(to), name: types[to].label, type: to,
        nodeIds: [] });
    }
    found.get(key).nodeIds.push(node.id);
  }
  return [...found.values()];
}

// Whether the newer version's field can take a value (review of plan 60, M8): a choice among its choices, a number, a
// switch's true or false, a list of pairs, a text; an expression everywhere but in pairs.
function takes(param, value) {
  if (param.kind === "pairs") return Array.isArray(value);
  if (typeof value === "string" && value.includes("{{")) return true;
  if (param.kind === "choice") return param.choices.some((one) => one.value === value);
  if (param.kind === "number") return typeof value === "number";
  if (param.kind === "switch") return typeof value === "boolean";
  return param.kind === "json" || typeof value === "string";
}

const same = (one, other) => JSON.stringify(one ?? null) === JSON.stringify(other ?? null);

// The steps updated that are still on the version they were updated to: {id: "updated"} (an Undo unmarks them).
export function stillUpdated(graph, marks) {
  return Object.fromEntries(Object.entries(marks).filter(([id, to]) => findNode(graph, id)?.type === to)
    .map(([id]) => [id, "updated"]));
}

// The offer's steps on the newer version, one step of Undo: the labels of the fields somebody filled in, and of the
// credentials, that the newer version does not take (audit of 24. 12. 2026: a step that added began to purge).
export function update(graph, offer, types) {
  const type = types[offer.type];
  const lost = new Set();
  record(graph);
  for (const id of offer.nodeIds) {
    const node = findNode(graph, id);
    const before = new Map((types[node.type]?.params || []).map((param) => [param.name, param]));
    const params = Object.fromEntries(type.params.map((param) => [param.name, defaultOf(param)]));
    for (const [name, value] of Object.entries(node.params)) {
      const param = type.params.find((one) => one.name === name);
      if (param && takes(param, value)) params[name] = value;
      else if (!same(value, before.get(name)?.default) && !same(value, "")) {
        lost.add((param || before.get(name))?.label ?? name);
      }
    }
    const credentials = {};
    for (const [name, chosen] of Object.entries(node.credentials || {})) {
      const old = types[node.type]?.credentials?.find((slot) => slot.name === name);
      const slot = (type.credentials || []).find((one) => one.name === name && (!old || same(one.types, old.types)));
      if (slot) credentials[name] = chosen;
      else lost.add(old?.label ?? name);
    }
    Object.assign(node, { type: offer.type, params, credentials });
  }
  return [...lost];
}

function storageOf(storage) {
  if (storage) return storage;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function hiddenList(workflow, storage) {
  try {
    return JSON.parse(storageOf(storage)?.getItem(KEY + workflow) || "[]");
  } catch {
    return [];
  }
}

// Not now: the offer of `to` hidden for the workflow in this browser (a newer one is offered again).
export function hidden(workflow, to, storage = null) {
  return hiddenList(workflow, storage).includes(to);
}

export function hide(workflow, to, storage = null) {
  const list = hiddenList(workflow, storage);
  if (!list.includes(to)) list.push(to);
  try {
    storageOf(storage)?.setItem(KEY + workflow, JSON.stringify(list));
  } catch {
    // a browser that keeps nothing offers it again next time
  }
}

// Steps offers a custom step in its newest version only (the older ones stay for the workflows that use them).
export function newestOnly(types) {
  const byName = Object.fromEntries(types.map((one) => [one.type, one]));
  return types.filter((one) => !newerOf(one.type, byName));
}
