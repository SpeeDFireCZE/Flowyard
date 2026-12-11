// SPDX-License-Identifier: AGPL-3.0-or-later
// A form's fields in Form start's window (plan 29): added, moved, changed and removed as new lists (the window
// commits each); a field's name follows its label until it is written by hand: ASCII, lower case, "_", unique.
export const FIELD_KINDS = ["text", "long_text", "number", "email", "date", "choice", "checkbox", "file", "page"];
// a condition names one of these (plan 44): a page or a file has no value to compare
const NO_VALUE = ["page", "file"];
const MAX_NAME = 64;
// names a form's send or its item uses itself (the server refuses them; review of plan 29, 5)
const RESERVED = ["csrf_token", "form_step", "submitted_by", "pow_challenge", "pow_signature", "pow_nonce"];

// a name as the server takes it: ASCII, lower case, "_" (review of plan 29, 11: one written by hand too)
function fit(text) {
  return String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase()
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, MAX_NAME - 3) || "field";
}

export function nameOf(label, taken) {
  const base = fit(label);
  const used = new Set([...taken, ...RESERVED]);
  if (!used.has(base)) return base;
  for (let number = 2; ; number += 1) {
    if (!used.has(`${base}_${number}`)) return `${base}_${number}`;
  }
}

export function addField(fields, kind) {
  const list = fields || [];
  return [...list, { kind, label: "", name: nameOf("", list.map((field) => field.name)), required: false, hint: "",
    options: [] }];
}

// A condition names an earlier field with a value: one that names a field no longer before it is dropped.
function kept(fields) {
  const before = new Map();
  return fields.map((field) => {
    const named = field.show_if?.field;
    const fine = !field.show_if || (before.has(named) && !NO_VALUE.includes(before.get(named)));
    before.set(field.name, field.kind);
    if (fine) return field;
    const { show_if: _gone, ...rest } = field;
    return rest;
  });
}

export function moveField(fields, index, by) {
  const to = index + by;
  if (to < 0 || to >= fields.length) return fields;
  const moved = [...fields];
  [moved[index], moved[to]] = [moved[to], moved[index]];
  return kept(moved);
}

export function removeField(fields, index) {
  return kept(fields.filter((_field, at) => at !== index));
}

// The fields a field's condition may name (plan 44): the earlier ones that have a value.
export function conditionChoices(fields, index) {
  return fields.slice(0, index).filter((field) => !NO_VALUE.includes(field.kind));
}

// The conditions a form's field may be shown by (plan 76), as the server's form_conditions.FORM_CONDITIONS.
export const FORM_CONDITIONS = ["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with",
  "is_empty", "is_not_empty"];
export const NO_VALUE_CONDITIONS = ["is_empty", "is_not_empty"];

// `condition`: {field, operator, is}, or null for none; equals is kept as before (no operator), one that needs no value
// keeps none.
export function setCondition(fields, index, condition) {
  return fields.map((field, at) => {
    if (at !== index) return field;
    const { show_if: _old, ...rest } = field;
    if (!condition?.field) return rest;
    const operator = condition.operator && condition.operator !== "equals" ? { operator: condition.operator } : {};
    const is = NO_VALUE_CONDITIONS.includes(condition.operator) ? "" : String(condition.is ?? "");
    return { ...rest, show_if: { field: condition.field, ...operator, is } };
  });
}

// `what`: a key of the field; options come as lines (empty ones dropped). A label changes the name too while the
// name is still the one the old label made.
export function setField(fields, index, what, value) {
  const before = fields[index]?.name;
  const changed = changeField(fields, index, what, value);
  const after = changed[index]?.name;
  if (before === after) return what === "kind" ? kept(changed) : changed;
  // a renamed field: the conditions that name it follow (plan 44)
  return changed.map((field) => (field.show_if?.field === before
    ? { ...field, show_if: { ...field.show_if, field: after } } : field));
}

function changeField(fields, index, what, value) {
  const others = fields.filter((_field, at) => at !== index).map((field) => field.name);
  return fields.map((field, at) => {
    if (at !== index) return field;
    if (what === "options") {
      return { ...field, options: String(value).split("\n").map((line) => line.trim()).filter(Boolean) };
    }
    if (what === "label") {
      const followed = field.name === nameOf(field.label, others);
      return { ...field, label: value, name: followed ? nameOf(value, others) : field.name };
    }
    if (what === "name") return { ...field, name: fit(value) };
    if (what === "required" && field.kind === "page") return field;  // a page is never required
    if (what === "kind" && value === "page") return { ...field, kind: value, required: false };
    return { ...field, [what]: value };
  });
}
