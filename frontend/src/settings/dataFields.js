// SPDX-License-Identifier: AGPL-3.0-or-later
// The fields of the data the step AI answers (plan 32): a name, a type and what it means; added, changed and
// removed as new lists (the window commits each). A name as the server takes it: letters, digits and _, from a letter.
export const DATA_TYPES = ["text", "number", "yes_no", "list"];
const MAX_NAME = 64;

function fit(text) {
  const plain = String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[^A-Za-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!plain) return "field";
  return (/^[A-Za-z]/.test(plain) ? plain : `f${plain}`).slice(0, MAX_NAME);
}

function unique(base, taken) {
  if (!taken.includes(base)) return base;
  for (let number = 2; ; number += 1) {
    if (!taken.includes(`${base}_${number}`)) return `${base}_${number}`;
  }
}

export function addDataField(fields) {
  const list = fields || [];
  return [...list, { name: unique("field", list.map((field) => field.name)), type: "text", description: "" }];
}

export function setDataField(fields, index, what, value) {
  return fields.map((field, at) => {
    if (at !== index) return field;
    // a name of its own: two alike would refuse the whole version (review of plan 32, M11)
    if (what === "name") return { ...field, name: unique(fit(value), fields.filter((_one, other) => other !== index)
      .map((one) => one.name)) };
    return { ...field, [what]: value };
  });
}
