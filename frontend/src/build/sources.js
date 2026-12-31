// SPDX-License-Identifier: AGPL-3.0-or-later
// What a value may be made from, as the window of plan 91 offers it: the fields of the data the step's window shows, by their names for
// people (customer.email, rows[0].id, unit price), with the value each has there.
import { filesIn, schemaOf } from "../run/schema.js";
import { seen } from "../run/seen.js";
import { readValue, sourceText } from "./chain.js";

// A name that needs no quotes. A CSV's " name" does: the blank is a part of it, and nobody would see it.
const NAME = String.raw`[^\s.[\]"](?:[^.[\]"]*[^\s.[\]"])?`;
const PLAIN = new RegExp(`^${NAME}$`);
const PIECE = new RegExp(String.raw`(?:^|\.)\s*(${NAME})\s*|\[(\d+)\]\s*|\[("(?:[^"\\]|\\.)*")\]\s*`, "y");
const ROOT = /^(?:vars|origin|steps|binary|workflow|execution|index|items|now)\b/;
const OF_THE_RUN = ["index", "workflow.name", "workflow.id", "execution.id", "execution.environment", "execution.started_at"];

// `beside`: where another root may stand too (operandOf), a field of its name is written ["workflow"].id.
export function pathText(path, beside = false) {
  let text = "";
  for (const one of path) {
    if (typeof one === "number") text += `[${one}]`;
    else if (!PLAIN.test(one) || (beside && !text && ROOT.test(one))) text += `[${JSON.stringify(one)}]`;
    else text += text ? `.${one}` : one;
  }
  return text;
}

// The names and places a text means; null when it means none.
export function pathOf(text) {
  const written = String(text ?? "").trim();
  if (written.startsWith(".")) return null; // a dot stands between two names
  const path = [];
  PIECE.lastIndex = 0;
  while (PIECE.lastIndex < written.length) {
    const found = PIECE.exec(written);
    if (!found) return null;
    const [, name, place, quoted] = found;
    if (quoted === undefined) path.push(name ?? Number(place));
    else {
      try {
        path.push(JSON.parse(quoted));
      } catch { // while it is being written
        return null;
      }
    }
  }
  return path;
}

// [{value, label, hint, isPadded}] for the field that offers them (settings/OfferedField.vue); of a list the first element's fields.
export function fieldsOf(items, beside = false) {
  return schemaOf(items).map(({ parts, sample, isPadded }) => {
    const text = pathText(parts.flatMap(({ name, inList }) => (inList ? [0, name] : [name])), beside);
    return { value: text, label: text, hint: seen(sample), isPadded };
  });
}

export function sideOffers(items) {
  const files = filesIn(items).flatMap(({ key }) => ["name", "mime", "size"].map((what) => {
    const ref = items.find((item) => item?.binary?.[key]).binary[key];
    const text = pathText(["binary", key, what]);
    return { value: text, label: text, hint: String(ref[what] ?? "") };
  }));
  return [...files, ...asOffers(OF_THE_RUN)];
}

// The last name on the way to it.
export function defaultName(source) {
  return (source.path ?? []).filter((one) => typeof one === "string").at(-1) ?? "";
}

// A value beside a number or a text (operations.js), written by somebody: a field of the input by its name for people, anything else as an
// expression has it (vars.rate).
export function operandOf(kind, text) {
  if (kind !== "field") return { kind, text };
  if (!ROOT.test(text.trim())) return { kind, text, source: { from: "input", path: pathOf(text) ?? [] } };
  const read = readValue(`{{ ${text} }}`);
  return { kind, text, source: read && !read.calls.length ? read.source : { from: "input", path: [] } };
}
// The same of another type; `kept`: what was written for each type, for going through them loses none.
export function retyped(kept, now, kind) {
  kept[now.kind] = now;
  return kept[kind] ?? operandOf(kind, "");
}
export function operandText({ kind, text, source }) {
  if (kind !== "field" || text !== undefined) return text;
  return source.from === "input" ? pathText(source.path, true) : sourceText(source);
}

// The names of the fields of an object, or of a list's objects (`kind`: which of the two a change takes), out of what the preview shows
// of it; none once it is cut.
export function namesIn(result, kind) {
  if (result?.kind !== kind) return [];
  let value;
  try {
    value = JSON.parse(result.result);
  } catch {
    return [];
  }
  const objects = (Array.isArray(value) ? value : [value]).filter((one) => one && typeof one === "object" && !Array.isArray(one));
  return [...new Set(objects.flatMap(Object.keys))];
}

// A text in pieces, its blanks at the ends, its tabs and the ends of its lines as signs: that is what is so often to be taken away.
const BLANKS = /^[ \u00a0]+|[ \u00a0]+$|\r\n|\n|\t/g;
const SIGNS = { "\t": "⇥", "\n": "↵", "\r\n": "↵" };
export function marked(text) {
  const pieces = [];
  let at = 0;
  for (const found of text.matchAll(BLANKS)) {
    const [blank] = found;
    if (found.index > at) pieces.push({ text: text.slice(at, found.index) });
    pieces.push({ text: SIGNS[blank] ?? "·".repeat(blank.length), blank: true });
    at = found.index + blank.length;
  }
  if (at < text.length) pieces.push({ text: text.slice(at) });
  return pieces;
}

// How the fields of a step are read (run/schema.js): as the value has it while it is of the step it was written for, else as its data say
// (`loaded`: {reader}, or nothing when they did not come).
export function readerOfStep(step, written, loaded) {
  return written?.from === "step" && written.step === step ? written.reader : loaded?.reader ?? "origin";
}

export const asOffers = (names) => names.map((one) => ({ value: one, label: one }));

// A text on one line, its line ends and tabs as signs; of a long one the beginning.
export function oneLine(text, most = Infinity) {
  const letters = text.length > most ? [...text.slice(0, 2 * most + 2)] : null; // a letter may be two characters of JavaScript
  const shown = letters && letters.length > most ? `${letters.slice(0, most).join("")}…` : text;
  return shown.replace(/\r\n|\n|\t/g, (sign) => SIGNS[sign]);
}
