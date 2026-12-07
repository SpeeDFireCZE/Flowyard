// SPDX-License-Identifier: AGPL-3.0-or-later
// The preview of expressions in a step's window (spec 2026-11-29-flowyard-regex-and-step-data-design.md;
// plan 18, Task 9): the parameters of one value (text, number, JSON) whose value holds `{{`, with the
// text the server works out for the first item of the step's input in a run. Rows (pairs, conditions)
// are not previewed (a later step).
const ONE_VALUE = ["text", "number", "json"];

export function previewed(params, values) {
  const found = [];
  for (const param of params) {
    if (!ONE_VALUE.includes(param.kind)) continue;
    const value = values?.[param.name];
    const text = typeof value === "string" ? value : value === undefined || value === null ? "" : JSON.stringify(value);
    if (text.includes("{{")) found.push([param.name, text]);
  }
  return found;
}
