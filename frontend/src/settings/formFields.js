// SPDX-License-Identifier: AGPL-3.0-or-later
// A form's fields in Form start's window (plan 29): added, moved, changed and removed as new lists (the window
// commits each); a field's name follows its label until it is written by hand: ASCII, lower case, "_", unique.
import { moveRow, numbered, removeRow } from "./fields.js";

export const FIELD_KINDS = ["text", "long_text", "number", "email", "date", "choice", "checkbox", "file", "page"];
// a condition names none of these (plan 44): a page or a file has no value to compare
const NO_VALUE = ["page", "file"];
const MAX_NAME = 64;
// names a form's send or its item uses itself (flowyard/form_fields.py RESERVED_NAMES refuses them; review of plan 29, 5)
const RESERVED = ["csrf_token", "form_page", "form_step", "submitted_by", "_files", "pow_challenge", "pow_signature",
  "pow_nonce"];
// letters a label or an option, and a hint have at most (nodes/forms.py)
export const MAX_LABEL = 200;
export const MAX_HINT = 500;

// a name as the server takes it: ASCII, lower case, "_" (review of plan 29, 11: one written by hand too)
function fit(text) {
  return String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase()
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, MAX_NAME - 3) || "field";
}

// A text as the server takes it: what nobody sees in it is gone, a no-break space pasted from a document a space.
function seen(text, most) {
  return [...String(text).replace(/[\p{Z}\s]/gu, " ").replace(/\p{C}/gu, "")].slice(0, most).join("");
}

export function nameOf(label, taken) {
  return numbered(fit(label), [...taken, ...RESERVED]);
}

export function addField(fields, kind) {
  return [...fields, { kind, label: "", name: nameOf("", fields.map((field) => field.name)), required: false, hint: "",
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
  return kept(moveRow(fields, index, by));
}

export function removeField(fields, index) {
  return kept(removeRow(fields, index));
}

// The fields a field's condition may name (plan 44): the earlier ones that have a value.
export function conditionChoices(fields, index) {
  return fields.slice(0, index).filter((field) => !NO_VALUE.includes(field.kind));
}

// The conditions a form's field may be shown by (plan 76), as the server's form_conditions.FORM_CONDITIONS.
export const FORM_CONDITIONS = ["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with",
  "is_empty", "is_not_empty"];
export const NO_VALUE_CONDITIONS = ["is_empty", "is_not_empty"];
// A field whose value is one of a few: a condition on one of another kind says nothing of it.
const OF_A_FEW = ["choice", "checkbox"];

// `condition`: {field, operator, is}, or null for none; equals is kept as before (no operator), one that needs no value
// keeps none.
export function setCondition(fields, index, condition) {
  return fields.map((field, at) => {
    if (at !== index) return field;
    const { show_if: _old, ...rest } = field;
    if (!condition?.field) return rest;
    const operator = condition.operator && condition.operator !== "equals" ? { operator: condition.operator } : {};
    const is = NO_VALUE_CONDITIONS.includes(condition.operator) ? "" : seen(condition.is ?? "", MAX_LABEL);
    return { ...rest, show_if: { field: condition.field, ...operator, is } };
  });
}

// `what`: a key of the field; options come as lines (empty ones dropped). A label changes the name too while the
// name is still the one the old label made.
export function setField(fields, index, what, value) {
  const before = fields[index]?.name;
  const changed = changeField(fields, index, what, value);
  const after = changed[index]?.name;
  if (what === "kind") {
    // "contains CZ" on a field that is a checkbox now would hold always: the condition starts again
    const anew = [fields[index].kind, value].some((kind) => OF_A_FEW.includes(kind));
    return kept(!anew ? changed : changed.map((field, at) => (at > index && field.show_if?.field === before
      ? { ...field, show_if: { field: before, is: "" } } : field)));
  }
  if (before === after) return changed;
  // a renamed field: the conditions that name it follow (plan 44)
  return changed.map((field) => (field.show_if?.field === before
    ? { ...field, show_if: { ...field.show_if, field: after } } : field));
}

function changeField(fields, index, what, value) {
  const others = fields.filter((_field, at) => at !== index).map((field) => field.name);
  return fields.map((field, at) => {
    if (at !== index) return field;
    if (what === "options") {
      return { ...field, options: String(value).split("\n").map((line) => seen(line.trim(), MAX_LABEL)).filter(Boolean) };
    }
    if (what === "label") {
      const label = seen(value, MAX_LABEL);
      const followed = field.name === nameOf(field.label, others);
      return { ...field, label, name: followed ? nameOf(label, others) : field.name };
    }
    if (what === "hint") return { ...field, hint: seen(value, MAX_HINT) };
    // one written by hand gets a number when another field has it: the conditions on that one went along
    if (what === "name") return { ...field, name: nameOf(value, others) };
    if (what === "required" && field.kind === "page") return field;  // a page is never required
    if (what === "kind" && value === "page") return { ...field, kind: value, required: false };
    return { ...field, [what]: value };
  });
}
