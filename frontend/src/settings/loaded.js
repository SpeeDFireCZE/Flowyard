// SPDX-License-Identifier: AGPL-3.0-or-later
// A field's choices loaded from the service (plan 67): a loaded list is kept while the step's window is open, under
// a key of the field, the credential and the values of the fields it needs, so a list never outlives what it was
// loaded with (the credential changed, the contract changed: asked anew).

// The step's slot whose credential a field's list is loaded with: its first.
export function slotOf(type) {
  return type.credentials?.[0]?.name || "";
}

export function loadKey(param, node, type) {
  const needs = param.load?.needs || [];
  return JSON.stringify([param.name, node.credentials?.[slotOf(type)] ?? null,
    needs.map((name) => node.params?.[name] ?? "")]);
}

// What must be chosen before the list can be loaded: {what: "credential"}, {what: "field", field: its label}, or null.
export function missingFor(param, node, type) {
  if (!node.credentials?.[slotOf(type)]) return { what: "credential" };
  const labels = Object.fromEntries((type.params || []).map((one) => [one.name, one.label]));
  const needed = (param.load?.needs || []).find((name) => !String(node.params?.[name] ?? "").trim());
  return needed ? { what: "field", field: labels[needed] || needed } : null;
}

// The needed fields' values, as the server takes them (params).
export function neededValues(param, node) {
  return Object.fromEntries((param.load?.needs || []).map((name) => [name, node.params?.[name] ?? ""]));
}
