// SPDX-License-Identifier: AGPL-3.0-or-later
// A newer version of a custom step, offered in the editor (plan 60; the owner, 7. 12.: installing one switches no
// workflow, a workflow that uses an older one offers the update). Update puts the newer version in the editor's
// content, its fields carried by name; it is saved and deployed as any change.
import { findNode, record } from "./graph.js";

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

// A copy of a field's default (null without one).
function defaultOf(param) {
  return JSON.parse(JSON.stringify(param.default ?? null));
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

// A field's value carried to the newer version, if it can take it (review of plan 60, M8): an expression always;
// else a choice among its choices, a number, a switch's true or false; otherwise its default.
export function carried(param, value) {
  if (typeof value === "string" && value.includes("{{")) return value;
  if (Array.isArray(param.choices) && !param.choices.includes(value)) return defaultOf(param);
  if (param.kind === "number" && typeof value !== "number") return defaultOf(param);
  if (param.kind === "switch" && typeof value !== "boolean") return defaultOf(param);
  return value;
}

// The steps updated that are still on the version they were updated to: {id: "updated"} (an Undo unmarks them).
export function stillUpdated(graph, marks) {
  return Object.fromEntries(Object.entries(marks).filter(([id, to]) => findNode(graph, id)?.type === to)
    .map(([id]) => [id, "updated"]));
}

// The offer's steps on the newer version, one step of Undo: {nodeIds, dropped} (the fields the newer one lacks).
export function update(graph, offer, types) {
  const type = types[offer.type];
  const names = new Set(type.params.map((param) => param.name));
  const dropped = [];
  record(graph);
  for (const id of offer.nodeIds) {
    const node = findNode(graph, id);
    const params = {};
    for (const param of type.params) {
      params[param.name] = param.name in node.params ? carried(param, node.params[param.name]) : defaultOf(param);
    }
    for (const name of Object.keys(node.params)) if (!names.has(name) && !dropped.includes(name)) dropped.push(name);
    node.type = offer.type;
    node.params = params;
  }
  return { nodeIds: [...offer.nodeIds], dropped };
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
