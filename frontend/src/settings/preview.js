// SPDX-License-Identifier: AGPL-3.0-or-later
// The preview of expressions in a step's window (spec 2026-11-29-flowyard-regex-and-step-data-design.md;
// plan 18, Task 9): the parameters of one value (a text, JSON) that hold `{{` and are shown, each value as it is stored
// (the server works out every text in it by itself, as a run does), and the workflow in the editor as the step reads it.
// Rows (pairs, conditions) are not previewed (a later step).
import { shown } from "./fields.js";

const ONE_VALUE = ["text", "json"];

// [[name, value], …]
export function previewed(params, values) {
  return params.filter((param) => ONE_VALUE.includes(param.kind) && shown(param, params, values)
    && JSON.stringify(values?.[param.name] ?? "").includes("{{")).map((param) => [param.name, values[param.name]]);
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
// together. `ask` gives the preview's answer to an expression ({status, body}); without one, as it is right for most.
export async function readerFor(name, ask) {
  const answer = await ask(`{{ origin[${JSON.stringify(name)}] is defined }}`).catch(() => null);
  return answer?.status === 200 && answer.body.ran && answer.body.error ? "steps" : "origin";
}
