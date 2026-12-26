// SPDX-License-Identifier: AGPL-3.0-or-later
// The versions of the steps (plan 66): Sort, Summarize, Switch and the SQL steps took fixed boxes in version 1 and
// take rows in version 2. The server converts every definition that comes in (flowyard/step_versions.py); the editor
// converts what it opens and what is pasted from an editor of before (review of plans 64-67), by the same rules —
// stepVersions.cases.json holds the cases both test suites read. Params already in rows are kept (rows win).
const isRows = (value) => Array.isArray(value) && value.every((row) => row && typeof row === "object" && !Array.isArray(row));
const without = (params, test) => Object.fromEntries(Object.entries(params).filter(([key]) => !test(key)));
const startsWith = (...starts) => (key) => starts.some((start) => key.startsWith(start));

function sort(params) {
  const rest = without(params, startsWith("field", "direction"));
  if (isRows(params.order)) return rest;
  const rows = [1, 2, 3].map((index) => ({ field: String(params[`field${index}`] || ""),
    direction: params[`direction${index}`] || "asc" })).filter((row) => row.field.trim());
  return { ...rest, order: rows.length ? rows : [{ field: "", direction: "asc" }] };
}

function summarize(params) {
  const rest = without(params, startsWith("operation", "field"));
  if (isRows(params.sums)) return rest;
  // version 1 counted by default with its first calculation (a calculation not given: its default)
  const operation = (index) => (`operation${index}` in params ? params[`operation${index}`] || ""
    : index === 1 ? "count" : "");
  const rows = [1, 2, 3].map((index) => ({ operation: operation(index), field: String(params[`field${index}`] || "") }));
  return { ...rest, sums: rows.filter((row) => row.operation) };
}

function switchCases(params) {
  const rest = without(params, (key) => key === "cases" || key.startsWith("case"));
  if (isRows(params.cases)) return { ...rest, cases: params.cases };
  const given = params.cases;
  const count = typeof given === "string" && /^\d+$/.test(given) && Number(given) >= 1 && Number(given) <= 10
    ? Number(given) : 4;
  return { ...rest, cases: Array.from({ length: count }, (_, index) => ({ id: String(index + 1),
    value: String(params[`case${index + 1}`] || "") })) };
}

const asText = (value) => (typeof value === "string" ? value : `{{ ${JSON.stringify(value)} }}`);

function sql(params) {
  const given = params.parameters;
  if (Array.isArray(given) && given.length && given.every((one) => one && typeof one === "object"
    && Object.keys(one).length === 1 && "value" in one)) return params;
  if (typeof given === "string" && given.trim()) return { ...params, parameters: [], parameters_list: given };
  return { ...params, parameters: Array.isArray(given) ? given.map((one) => ({ value: asText(one) })) : [] };
}

// Version 2 to 3 of Switch (plan 76): each case a condition, equals as version 2 compared.
function switchConditions(params) {
  if (!Array.isArray(params.cases)) return params;
  return { ...params, cases: params.cases.map((row) => (row && typeof row === "object"
    ? { id: row.id, operator: row.operator ?? "equals", value: row.value } : row)) };
}

// Each type's conversions from version 1 on, as the server's step_versions.STEPS: the first gives version 2, the next 3.
const STEPS = { sort: [sort], summarize: [summarize], switch: [switchCases, switchConditions], postgres: [sql],
  mysql: [sql] };

// The node in its type's latest version when it is of one before, with parameters when it came without; else the same node.
export function upgradeNode(node) {
  if (node && typeof node === "object" && (node.params ?? null) === null) return upgradeNode({ ...node, params: {} });
  // its own conversions only: "constructor" or "toString" names none (the code-simplifier of 1.2.0)
  const steps = node && typeof node.type === "string" && Object.hasOwn(STEPS, node.type) ? STEPS[node.type] : null;
  const version = node?.type_version ?? 1;
  if (!steps || !Number.isInteger(version) || version < 1 || version > steps.length) return node;
  const params = node.params && typeof node.params === "object" ? node.params : {};
  return { ...node, type_version: steps.length + 1,
    params: steps.slice(version - 1).reduce((made, convert) => convert(made), params) };
}
