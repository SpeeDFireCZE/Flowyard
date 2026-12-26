// SPDX-License-Identifier: AGPL-3.0-or-later
// The fields of the data the step AI answers (plan 32): a name, a type and what it means; added, changed and
// removed as new lists (the window commits each). A name as the server takes it: letters, digits and _, from a letter.
import { numbered, removeRow, setRow } from "./fields.js";

export const DATA_TYPES = ["text", "number", "yes_no", "list"];
const MAX_NAME = 64;

function fit(text) {
  const plain = String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[^A-Za-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!plain) return "field";
  return (/^[A-Za-z]/.test(plain) ? plain : `f${plain}`).slice(0, MAX_NAME - 3);  // room for the _2 of a second one
}

export function addDataField(fields) {
  return [...fields, { name: numbered("field", fields.map((field) => field.name)), type: "text", description: "" }];
}

// The field's name typed, made one of its own: two alike would refuse the whole version (review of plan 32, M11).
export function renameDataField(fields, index, name) {
  return setRow(fields, index, "name", numbered(fit(name), removeRow(fields, index).map((field) => field.name)));
}
