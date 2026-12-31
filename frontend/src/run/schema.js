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

// Adds the fields of `data` to `tree` (name -> {value, hasOther: something of it is no text, isPadded: a text of it has blanks or ends of lines
// around it, children}), the first value of each that is not empty kept (its kind decides how a field under it is read: a list that is null in
// the first item gave paths that read nothing); the fields of the objects in a list go under the list (the usual answer {data: [{id, name}]}).
function gather(tree, data) {
  for (const [name, value] of Object.entries(data)) {
    if (!tree.has(name)) tree.set(name, { value, hasOther: false, isPadded: false, children: new Map() });
    const field = tree.get(name);
    field.value ??= value;
    const type = typeOf(value);
    field.hasOther ||= type !== "text" && type !== "empty";
    field.isPadded ||= type === "text" && value !== value.trim();
    if (type === "object") gather(field.children, value);
    if (type === "list") {
      for (const element of value.slice(0, 20)) {
        if (typeOf(element) === "object") gather(field.children, element);
      }
    }
  }
}

// What a field of the input dragged from the Input panel carries besides its expression: its plain path (plan 65).
export const FIELD_TYPE = "application/x-flowyard-field";
export const FILE_TYPE = "application/x-flowyard-file"; // and a file of it: its key

// Every field of the items, in the order first seen, nested under its parent (a list's objects under
// "list[]"): [{id, path, name, depth, type, sample, isPadded, parts}], at most MAX_FIELDS; `id` is the line's
// own key (a key "a.b" and a field b of a have one path); `parts` the names on the way, each with
// whether it is in a list ([{name, inList}]; expressionOf).
export function schemaOf(items) {
  const tree = new Map();
  for (const item of items || []) {
    if (item && item.json && typeof item.json === "object") gather(tree, item.json);
  }
  const fields = [];
  const walk = (branch, prefix, depth, inList, parts) => {
    for (const [name, { value, hasOther, isPadded, children }] of branch) {
      if (fields.length >= MAX_FIELDS) return;
      const path = prefix ? `${prefix}${inList ? "[]" : ""}.${name}` : name;
      const type = typeOf(value);
      const mine = [...parts, { name, inList }];
      fields.push({ id: String(fields.length), path, name, depth, type, sample: sampleOf(value), isPadded: isPadded && !hasOther, parts: mine });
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

export function sizeText(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// The files of the items by the names a step takes them by, in the order first seen, each with the first one of that name:
// they are no part of the data, and an item with a file alone looked empty (the owner, 27. 12.).
export function filesIn(items) {
  const found = new Map();
  for (const item of items || []) {
    for (const [key, ref] of Object.entries(item?.binary || {})) {
      if (!found.has(key)) found.set(key, { key, sample: `${ref.name} (${ref.mime}, ${sizeText(ref.size)})` });
    }
  }
  return [...found.values()];
}

// The table of the items: {columns (of the first items, at most MAX_COLUMNS), files (the names of their files, columns behind
// those), rows (the first MOST_ITEMS, each its number and its cells as text), more (how many rows are not shown)}.
export function tableOf(items) {
  const columns = [];
  for (const item of items.slice(0, 20)) {
    for (const key of Object.keys(item?.json || {})) {
      if (!columns.includes(key) && columns.length < MAX_COLUMNS) columns.push(key);
    }
  }
  const files = filesIn(items.slice(0, 20)).map((file) => file.key).slice(0, MAX_COLUMNS);
  const rows = items.slice(0, MOST_ITEMS).map((item, index) => [String(index + 1),
    ...columns.map((column) => cell(item?.json?.[column])), ...files.map((key) => item?.binary?.[key]?.name ?? "")]);
  return { columns, files, rows, more: Math.max(0, items.length - MOST_ITEMS) };
}

const WORD = /^[A-Za-z_][A-Za-z0-9_]*$/;

// A name behind what holds it: .city, or in brackets when it is no plain word.
function keyed(name) {
  return WORD.test(name) ? `.${name}` : `[${JSON.stringify(name)}]`;
}

// A field as an expression to put in a parameter (plan 18, Task 10): of this step's input ({{ json.a.b }}), or of an
// earlier step by its name: the item of it this one was made of ({{ origin["Fetch"].a.b }}; the owner, 28. 12.: the first
// one was read for every item), or with `reader` "steps" its first item ({{ steps["Fetch"][0].a.b }}; readerFor in
// settings/preview.js). A list is read at its first element. Of a text with blanks around it only the words are wanted (the owner, 29. 12.:
// "exists" that a command had printed fitted no "exists").
export function expressionOf(field, stepName = null, reader = "origin") {
  const name = JSON.stringify(stepName);
  let text = stepName === null ? "json" : reader === "steps" ? `steps[${name}][0]` : `origin[${name}]`;
  for (const { name, inList } of field.parts) {
    if (inList) text += "[0]";
    text += keyed(name);
  }
  return `{{ ${text}${field.isPadded ? " | trim" : ""} }}`;
}

// The name of a file of the item, for a text: its bytes go on only where a step takes the file by its key.
export function fileExpression(key) {
  return `{{ binary${keyed(key)}.name }}`;
}
