// SPDX-License-Identifier: AGPL-3.0-or-later
// A value as the window holds it while somebody works on it, on its line (plan 92: a text may be joined from several): where it is from, what
// was written as the field of each source (going through the sources with the arrows loses none), a text of one's own, and the changes. Each
// line and each change has a key of its own. Nothing is changed in place: every function gives a new line.
import { OTHERS } from "./chain.js";
import { emptyOf, problemsOf, writeBuild, writeParts } from "./operations.js";
import { pathOf, pathText, readerOfStep } from "./sources.js";

let last = 0;
const newKey = () => (last += 1);
export const keyed = (line) => ({ ...line, changes: line.changes.map((one) => (one.key ? one : { ...one, key: newKey() })) });

export function lineOf({ source, changes }) {
  const line = keyed({ key: newKey(), from: source.from, step: source.step ?? "", written: {}, own: source.text ?? "", changes, opened: source });
  return source.path ? withField(line, pathText(source.path)) : line;
}

// What is chosen as its source: "input", "item", "variable", "text", "now", "other", or "step:" and the name of the step
export const chosenOf = (line) => (line.from === "step" ? `step:${line.step}` : line.from);
export function withSource(line, chosen) {
  return { ...line, ...(chosen.startsWith("step:") ? { from: "step", step: chosen.slice(5) } : { from: chosen, step: "" }) };
}
export const fieldOf = (line) => line.written[chosenOf(line)] ?? "";
export const withField = (line, text) => ({ ...line, written: { ...line.written, [chosenOf(line)]: text } });

// A field picked by its name. Of a text with blanks around it only the words are wanted (`isPadded`; plan 95): the change that takes them away
// comes with it, and goes with it when another field is picked before a change of one's own.
export function withChosen(line, text, isPadded) {
  const next = withField(line, text);
  if (line.changes.some((one) => !one.isGiven)) return next; // one's own: all of them stay
  if (!isPadded) return { ...next, changes: [] };
  return line.changes.length ? next : keyed({ ...next, changes: [{ ...emptyOf("trim"), isGiven: true }] });
}

const OF_NO_FIELD = ["text", "now", "item"];
export function sourceProblem(line) {
  if (OF_NO_FIELD.includes(line.from)) return "";
  const path = pathOf(fieldOf(line));
  if (!path || (line.from === "other" && path.length && !OTHERS.includes(path[0]))) return "This is not a field name.";
  return path.length ? "" : "Choose a field.";
}

// `loaded`: {name of a step: what is known of its data} (useOffers.js)
export function sourceOf(line, loaded) {
  if (line.from === "text") return { from: "text", text: line.own };
  if (OF_NO_FIELD.includes(line.from)) return { from: line.from };
  const path = pathOf(fieldOf(line));
  if (line.from !== "step") return { from: line.from, path };
  return { from: "step", step: line.step, reader: readerOfStep(line.step, line.opened, loaded[line.step]), path };
}
const buildOf = (line, loaded) => ({ source: sourceOf(line, loaded), changes: line.changes });

const isWritten = (change) => !Object.keys(problemsOf(change)).length;
export const isReady = (line) => !sourceProblem(line) && line.changes.every(isWritten);

// The text of the value by itself, and the one of all of them with the texts between (parts.js); null while something is missing.
export const textOf = (line, loaded) => (isReady(line) ? writeBuild(buildOf(line, loaded)) : null);
export function wholeOf({ texts, values }, loaded) {
  return values.every(isReady) ? writeParts({ texts, values: values.map((one) => buildOf(one, loaded)) }) : null;
}

// The text of the value as it is made from its source alone, after the first change, after two…, up to the first that cannot be written.
export function stagesOf(line, loaded) {
  if (sourceProblem(line)) return [];
  const source = sourceOf(line, loaded);
  const bad = line.changes.findIndex((one) => !isWritten(one));
  const sure = bad < 0 ? line.changes.length : bad;
  return Array.from({ length: sure + 1 }, (_one, count) => writeBuild({ source, changes: line.changes.slice(0, count) }));
}
