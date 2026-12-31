// SPDX-License-Identifier: AGPL-3.0-or-later
// The names a field of the input offers (plan 65): from the items the Input panel shows (the run's, or what the steps
// before gave), as the panel's schema reads them — paths with a dot for depth, never through a list, at most DEPTH
// deep; "list" only the fields holding a list; "file" the names of the items' files.
import { schemaOf } from "../run/schema.js";

const DEPTH = 4;
const canBeNamed = ({ parts }) => parts.every((part) => part.name.trim());

export function fieldNames(items, kind) {
  if (kind === "file") {
    return [...new Set((items || []).flatMap((item) => Object.keys(item?.binary || {})))].sort();
  }
  const names = schemaOf(items || []).filter((field) => !field.path.includes("[]") && field.depth < DEPTH && canBeNamed(field)
    && (kind !== "list" || field.type === "list")).map((field) => field.path);
  return [...new Set(names)].sort();
}

// The parts of a list of names separated by commas, as the steps read it (nodes/values.py: names): [{at, where it begins, name}]. One
// with a comma in it stands in quotes, as in a CSV: id, "Price, CZK" (plan 95). Those of an expression are its own.
export function partsOf(list) {
  const text = String(list ?? "");
  const one = /\s*(?:"((?:[^"]|"")*)"\s*(?=,|$)|((?:\{\{[^]*?\}\}|[^,])*))(,|$)/y;
  const parts = [];
  let comma;
  do {
    const at = one.lastIndex;
    const found = one.exec(text);
    parts.push({ at, name: (found[1]?.replaceAll('""', '"') ?? found[2]).trim() });
    comma = found[3];
  } while (comma);
  return parts;
}

const written = (name) => (!name.includes("{{") && /^"|,/.test(name) ? `"${name.replaceAll('"', '""')}"` : name);

// A name added to such a list, once.
export function addName(value, name) {
  const names = partsOf(value).map((one) => one.name).filter(Boolean);
  return [...new Set([...names, name.trim()])].map(written).join(", ");
}
