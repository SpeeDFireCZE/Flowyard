// SPDX-License-Identifier: AGPL-3.0-or-later
// What a value is compared with in a condition (plan 92): {kind: "text", text}, which is as good for a number; {kind: "field", source, text}
// (sources.js operandOf); or {kind: "expression", text}, one typed by hand that is more than a field and stays so.
import { UNARY } from "../graph.js";
import { readValue, writeValue } from "./chain.js";
import { operandProblem } from "./operations.js";

export const isUnary = (operator) => UNARY.includes(operator);
// Its words, out of the step's choices [{value, label}]
export const labelOf = (operator, operators) => operators.find((one) => one.value === operator)?.label;

export function readRight(stored) {
  const text = String(stored ?? "");
  const value = readValue(text);
  if (value && !value.calls.length && !value.before && !value.after) {
    const { source } = value;
    if (source.from === "text") return { kind: "text", text: source.text };
    if (source.from !== "item") return { kind: "field", source };
  }
  return { kind: "expression", text };
}

export function writeRight({ kind, text, source }) {
  if (kind === "expression") return text;
  return writeValue({ source: kind === "field" ? source : { from: "text", text } });
}

export const rightProblem = (operator, right) => (!isUnary(operator) && operandProblem(right)) || "";

// The row of a condition (nodes/conditions.py), `right` as it is written there. What stood beside an "is empty" would still be worked out by
// a run, and nobody would see it.
export const conditionOf = (left, operator, right) => ({ left, operator, right: isUnary(operator) ? "" : right });
