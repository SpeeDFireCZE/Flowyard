// SPDX-License-Identifier: AGPL-3.0-or-later
// The preview of a step's window (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18, Task 9): what its parameters give in
// the run that is shown, asked of the server, which works every text out by itself as a run does; and the workflow in the editor as the
// step reads it. A value by itself (a text, JSON), rows of a name and a value (plan 91), conditions with the groups they stand in and how
// many of the items meet them (plans 92 to 94), and how many items Switch sends where (plan 93).
import { seen } from "../run/seen.js";
import { language, t } from "../texts.js";
import { hasExpression } from "./expressions.js";
import { shown, unitOf } from "./fields.js";
import { groupOf, tidied } from "./groups.js";

export const MOST = { values: 60, letters: 40_000 }; // as one call takes (runs/preview.py)
export const lettersOf = (texts) => texts.reduce((sum, text) => sum + String(text).length + 1, 0); // as the server counts them
const listOf = (value) => (Array.isArray(value) ? value : []);

// As a run takes them (nodes/conditions.py, flow.py): the condition a row is, all of them in their groups, what Switch sorts by (or null)
export const conditionIn = (row) => ({ left: row?.left ?? "", operator: row?.operator || "equals", right: row?.right ?? "" });
export const conditionsIn = (rows, combine) => ({ conditions: rows.map((row) => ({ ...conditionIn(row), group: groupOf(row) })), combine });
export function switchIn(type, values) {
  if (type.counted_outputs !== "cases") return null;
  const cases = listOf(values?.cases).map(({ id, operator, value }) => ({ id: String(id), operator: operator || "equals", value: value ?? "" }));
  return { value: values?.value ?? "", cases, other: values?.other !== false };
}

// Whether what is said was asked of something else (`of`) than what stands there now
export const isOlder = (said, asked) => JSON.stringify(said?.of) !== JSON.stringify(asked);

const number = (one) => new Intl.NumberFormat(language()).format(one);
const failing = (count) => (count ? t("cannot be worked out: {count}", { count: number(count) }) : "");
const isWhole = ({ of, all }) => of >= all; // else the first ones were counted, of more

// So many of the counted items meet it, and for so many nobody can tell, in words: {items, failed}. Null when nothing was counted, or the
// records of the run do not say it.
export function countOf(counted, met, failed) {
  if (!counted || met === null) return null;
  const said = { met: number(met), count: number(counted.of) };
  return { items: isWhole(counted) ? t("Met by {met} of {count} items", said) : t("Met by {met} of the first {count} items", said), failed: failing(failed) };
}

// So many of them go there (Switch)
function goingTo(counted, count) {
  const said = { met: number(count), count: number(counted.of) };
  return isWhole(counted) ? t("{met} of {count} items", said) : t("{met} of the first {count} items", said);
}

const saidBy = ({ error, result }) => (error ? { error } : { text: result === "" ? t("empty#a value") : seen(result) });

// As many of the texts' owners as one call takes: those that still fit
function fitting(owners, textsOf) {
  let letters = 0;
  return owners.slice(0, MOST.values).filter((one) => (letters += lettersOf(textsOf(one))) <= MOST.letters);
}

// The question of a parameter, by its kind: {body, read, quiet} (questions); null when there is nothing to ask.
function ofOne({ name }, values) {
  const value = values?.[name];
  if (!JSON.stringify(value ?? "").includes("{{")) return null;
  return { body: { value }, read: (answer) => ({ [name]: saidBy(answer) }) };
}

// A number: what is none is said as a run would say it (plan 96)
function ofNumber(param, values, { type, params }) {
  const asked = ofOne(param, values);
  return asked && { ...asked, body: { ...asked.body, number: { type, name: param.name, unit: unitOf(param, params, values) } } };
}

function ofPairs({ name, plain_values: isPlain }, values) {
  const found = listOf(values?.[name]).map((row, place) => [place, row?.value]).filter(([, value]) => hasExpression(value));
  const asked = isPlain ? [] : fitting(found, ([, value]) => [value]);
  if (!asked.length) return null;
  return { body: { values: asked.map(([, value]) => value) }, read({ results }) {
    const rows = asked.map(([place, value], at) => [place, { ...saidBy(results[at]), of: value }]);
    return { [name]: { rows: Object.fromEntries(rows) } };
  } };
}

// How the conditions of the parameter `name` are joined within a group: "all" or "any", by the parameter that says so
export function combineOf(params, name, values) {
  const joins = params.find((param) => param.joins === name);
  return values?.[joins.name] ?? joins.default;
}

// All of them, those without an expression too: they hold together, or not. One moved to another group is the same one still.
function ofConditions({ name }, values, { params }) {
  const all = conditionsIn(tidied(listOf(values?.[name])), combineOf(params, name, values));
  const asked = fitting(all.conditions, ({ left, right }) => [left, right]);
  if (!asked.length) return null;
  const areAll = asked.length > 1 && asked.length === all.conditions.length;
  return { body: { values: [], conditions: asked, combine: all.combine }, read({ conditions, together, counted }) {
    const rows = conditions.map((one, at) => ({ ...one, count: countOf(counted, one.met, one.failed), of: conditionIn(asked[at]) }));
    const whole = { ...together, count: countOf(counted, counted?.met, counted?.failed), of: all };
    return { [name]: { rows, together: areAll ? whole : null } };
  } };
}

// Switch: how many items go to each case, and to Other, or nowhere
function ofCases({ name }, values, type) {
  const asked = switchIn(type, values);
  if (!asked?.cases.length || ![asked, ...asked.cases].some(({ value }) => hasExpression(value))) return null;
  return { quiet: true, body: { values: [], switch: asked }, read({ routes, counted }) {
    if (!counted) return {};
    const { rows, count } = (counted.all === 1 ? theOne : theMany)(asked, routes, counted);
    return { [name]: { rows, of: asked }, ...(count && { other: { count, of: asked } }) };
  } };
}

function theMany({ cases, other }, routes, counted) {
  const sent = Object.values(routes).reduce((sum, one) => sum + one, 0);
  const items = goingTo(counted, other ? routes.other ?? 0 : counted.of - counted.failed - sent); // of no case
  return { rows: cases.map(({ id }) => ({ text: goingTo(counted, routes[id] ?? 0) })),
    count: { items: other ? items : t("Go nowhere: {items}", { items }), failed: failing(counted.failed) } };
}

// A single item, in words: where it goes, for nothing else in the window says it
function theOne({ cases, other }, routes, { failed }) {
  const here = t("The item goes here.");
  const rows = cases.map(({ id }) => (routes[id] ? { text: here } : null));
  if (failed) return { rows, count: { items: "", failed: t("The item cannot be worked out: a run fails at it.") } };
  if (rows.some(Boolean)) return { rows, count: null };
  return { rows, count: { items: other ? here : t("The item goes nowhere: it fits no case."), failed: "" } };
}
const QUESTIONS = { text: ofOne, json: ofOne, number: ofNumber, pairs: ofPairs, conditions: ofConditions, rows: ofCases };

// What the window asks about the step's parameters that are shown: [{name, body: what goes to the server, read(its answer): {a parameter:
// what stands under it}, quiet: without data nothing is said}, …].
export function questions(type, values) {
  return type.params.filter((param) => shown(param, type.params, values))
    .map((param) => ({ name: param.name, ...QUESTIONS[param.kind]?.(param, values, type) })).filter(({ body }) => body);
}

// The connections into the step `node`, in the order the engine joins them (its inputs in theirs, a turned-off one and a
// loop's way back left out), and the steps' names by their ids: runs/preview.Now.
export function nowOf(node, inputs, edges, steps) {
  const into = inputs.filter((input) => input !== "back").flatMap((input) => edges
    .filter((edge) => edge.to === node.id && edge.input === input && !edge.disabled).map((edge) => [edge.from, edge.output]));
  return { into, names: Object.fromEntries(steps.map((step) => [step.id, step.name])) };
}

// How a field of an earlier step is read (schema.js, expressionOf): "origin", the item of it this one was made of, or
// "steps", its first item, where the run that is shown says that nobody can tell which: a step between puts the items
// together. Where only its records do not say it (`untold`: in a loop, of a long run), the run itself does. `ask` gives the preview's answer to an
// expression ({status, body}); without one, as it is right for most.
export async function readerFor(name, ask) {
  const answer = await ask(`{{ origin[${JSON.stringify(name)}] is defined }}`).catch(() => null);
  return answer?.status === 200 && answer.body.ran && answer.body.error && !answer.body.untold ? "steps" : "origin";
}
