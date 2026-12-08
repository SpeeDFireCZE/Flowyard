// SPDX-License-Identifier: AGPL-3.0-or-later
// The names a field of the input offers (plan 65): from the items the Input panel shows (the run's, or what the steps
// before gave), as the panel's schema reads them — paths with a dot for depth, never through a list, at most DEPTH
// deep; "list" only the fields holding a list; "file" the names of the items' files.
import { schemaOf } from "../run/schema.js";

const DEPTH = 4;

export function fieldNames(items, kind) {
  if (kind === "file") {
    return [...new Set((items || []).flatMap((item) => Object.keys(item?.binary || {})))].sort();
  }
  const names = schemaOf(items || []).filter((field) => !field.path.includes("[]") && field.depth < DEPTH
    && (kind !== "list" || field.type === "list")).map((field) => field.path);
  return [...new Set(names)].sort();
}

// A name added to a list of names separated by commas, once.
export function addName(value, name) {
  const names = String(value ?? "").split(",").map((one) => one.trim()).filter(Boolean);
  return (names.includes(name) ? names : [...names, name]).join(", ");
}
