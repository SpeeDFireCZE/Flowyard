// SPDX-License-Identifier: AGPL-3.0-or-later
// The steps an expression or the Code step's JavaScript reads by their names: steps["Order"][0].id, steps['Order'],
// steps.Order and steps.get("Order"); so with origin, the item of a step this one was made of. A step renamed, or copied
// under a new name, takes them with it: they gave nothing afterwards, and the run was a success (audit of 24. 12. 2026: a
// call went to another address). The server's check finds the names nobody has (flowyard/step_names.py);
// stepNames.cases.json holds the cases both read.
import { LongNumber } from "./exact.js";
import { QUOTED, parts } from "./settings/expressions.js";

const TEXT = QUOTED + "|`[^`\\\\$]*(?:\\\\[^][^`\\\\$]*)*`";  // also Code's in backticks, with nothing worked out in it
// Never a field called steps of something else (json.steps); { ...steps["Order"][0] } is no field. No lookbehind: a browser
// that does not know it (Safari before 16.4) would not read this file.
const READ = new RegExp(String.raw`(^|\.\.\.|[^\p{L}\p{N}_$.\])])((?:steps|origin)\s*)(?:((?:\?\.\s*)?\[\s*)(${TEXT})(\s*\])`
  + String.raw`|(\??\.\s*get\(\s*)(${TEXT})|(\?)?\.\s*([\p{L}_][\p{L}\p{N}_]*))`, "gu");
const OF_THE_MAPPING = ["get", "items", "keys", "values", "copy"]; // steps.items(): no step

function written(quoted) {
  try {
    return JSON.parse(quoted);
  } catch { // in single quotes or backticks, or an escape JSON does not have
    return quoted.slice(1, -1).replace(/\\([^])/g, "$1");
  }
}

function inExpression(part, names) {
  return part.replace(READ, (whole, before, steps, open, bracketed, close, get, got, maybe, word) => {
    const quoted = bracketed ?? got;
    if (quoted === undefined && OF_THE_MAPPING.includes(word)) return whole;
    const next = names.get(quoted === undefined ? word : written(quoted));
    if (next === undefined) return whole;
    const said = JSON.stringify(next);
    if (bracketed !== undefined) return before + steps + open + said + close;
    return before + (got === undefined ? `${steps}${maybe ? "?." : ""}[${said}]` : steps + get + said);
  });
}

// `text` with every step it reads under a name of `names` (a Map: the old name → the new one) read under the new one;
// `code`: JavaScript, else only what stands in {{ }}.
export function renamedIn(text, names, code = false) {
  if (code) return inExpression(text, names);
  // one that is not closed is none yet
  return parts(text).map((one) => (one.expr && one.text.endsWith("}}") ? inExpression(one.text, names) : one.text)).join("");
}

// The same in every text of a parameter's value.
function renamedWithin(value, names, code) {
  if (typeof value === "string") return value.includes("steps") || value.includes("origin") ? renamedIn(value, names, code) : value;
  if (Array.isArray(value)) return value.map((one) => renamedWithin(one, names, code));
  if (value === null || typeof value !== "object" || value instanceof LongNumber) return value;
  return Object.fromEntries(Object.entries(value).map(([key, one]) => [key, renamedWithin(one, names, code)]));
}

// A step's params with the names put in.
export function paramsRenamed(node, names) {
  return Object.fromEntries(Object.entries(node.params || {}).map(([name, value]) => [name,
    renamedWithin(value, names, node.type === "code" && name === "code")]));
}

// Whether a step reads one of `names` (a Set).
export function reads(node, names) {
  const marked = new Map([...names].map((name) => [name, `${name}\u0000`]));
  return JSON.stringify(paramsRenamed(node, marked)) !== JSON.stringify(node.params || {});
}
