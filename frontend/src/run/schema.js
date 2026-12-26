// SPDX-License-Identifier: AGPL-3.0-or-later
// The views of a step's items (design of the runs in the editor; plan 16, Task 2): the schema - every
// field of the items with its type and a sample - and the table, the first rows of it. Pure, so the
// window shows a thousand items without freezing (Review Focus 3).
import { LongNumber } from "../exact.js";

const MAX_FIELDS = 200;
const MAX_SAMPLE = 80;
export const MOST_ITEMS = 100;  // of them the table and the JSON show
const MAX_COLUMNS = 12;

function typeOf(value) {
  if (value === null || value === undefined) return "empty";
  if (value instanceof LongNumber) return "number";
  if (Array.isArray(value)) return "list";
  if (typeof value === "object") return "object";
  if (typeof value === "number") return "number";
  if (typeof value === "boolean") return "yes/no";
  return "text";
}

function sampleOf(value) {
  const type = typeOf(value);
  if (type === "list") return `[${value.length}]`;
  if (type === "object") return "{…}";
  if (type === "empty") return "null";
  const text = String(value);
  return text.length > MAX_SAMPLE ? `${text.slice(0, MAX_SAMPLE)}…` : text;
}

// Adds the fields of `data` to `tree` (name -> {value, children}), the first value of each that is not empty kept (its
// kind decides how a field under it is read: a list that is null in the first item gave paths that read nothing); the
// fields of the objects in a list go under the list (the usual answer {data: [{id, name}]}).
function gather(tree, data) {
  for (const [name, value] of Object.entries(data)) {
    if (!tree.has(name)) tree.set(name, { value, children: new Map() });
    else tree.get(name).value ??= value;
    const type = typeOf(value);
    if (type === "object") gather(tree.get(name).children, value);
    if (type === "list") {
      for (const element of value.slice(0, 20)) {
        if (typeOf(element) === "object") gather(tree.get(name).children, element);
      }
    }
  }
}

// What a field of the input dragged from the Input panel carries besides its expression: its plain path (plan 65).
export const FIELD_TYPE = "application/x-flowyard-field";

// Every field of the items, in the order first seen, nested under its parent (a list's objects under
// "list[]"): [{id, path, name, depth, type, sample, parts}], at most MAX_FIELDS; `id` is the line's
// own key (a key "a.b" and a field b of a have one path); `parts` the names on the way, each with
// whether it is in a list ([{name, inList}]; expressionOf).
export function schemaOf(items) {
  const tree = new Map();
  for (const item of items || []) {
    if (item && item.json && typeof item.json === "object") gather(tree, item.json);
  }
  const fields = [];
  const walk = (branch, prefix, depth, inList, parts) => {
    for (const [name, { value, children }] of branch) {
      if (fields.length >= MAX_FIELDS) return;
      const path = prefix ? `${prefix}${inList ? "[]" : ""}.${name}` : name;
      const type = typeOf(value);
      const mine = [...parts, { name, inList }];
      fields.push({ id: String(fields.length), path, name, depth, type, sample: sampleOf(value), parts: mine });
      walk(children, path, depth + 1, type === "list", mine);
    }
  };
  walk(tree, "", 0, false, []);
  return fields;
}

function cell(value) {
  if (value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

// The table of the items: {columns (of the first items, at most MAX_COLUMNS), rows (the first
// MOST_ITEMS, each its number and its cells as text), more (how many rows are not shown)}.
export function tableOf(items) {
  const columns = [];
  for (const item of items.slice(0, 20)) {
    for (const key of Object.keys(item?.json || {})) {
      if (!columns.includes(key) && columns.length < MAX_COLUMNS) columns.push(key);
    }
  }
  const rows = items.slice(0, MOST_ITEMS).map((item, index) =>
    [String(index + 1), ...columns.map((column) => cell(item?.json?.[column]))]);
  return { columns, rows, more: Math.max(0, items.length - MOST_ITEMS) };
}

// A field as an expression to put in a parameter (plan 18, Task 10): of this step's input
// ({{ json.a.b }}), or of an earlier step's first item by its name ({{ steps["Fetch"][0].a.b }}); a name
// that is no plain word goes in brackets, and a list is read at its first item.
const WORD = /^[A-Za-z_][A-Za-z0-9_]*$/;

export function expressionOf(field, stepName = null) {
  let text = stepName === null ? "json" : `steps[${JSON.stringify(stepName)}][0]`;
  for (const { name, inList } of field.parts) {
    if (inList) text += "[0]";
    text += WORD.test(name) ? `.${name}` : `[${JSON.stringify(name)}]`;
  }
  return `{{ ${text} }}`;
}
