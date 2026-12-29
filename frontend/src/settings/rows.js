// SPDX-License-Identifier: AGPL-3.0-or-later
// A new row of a param of rows (plan 66: Sort's order, Summarize's sums, Switch's cases, the SQL steps' parameters); the
// rest is as for the window's other rows (fields.js). A param with ids (Switch) gives it the next free number as its id: the
// id is the case's output, so it never changes when rows around it are added, removed or moved.
const MAX = 200;

export function canAdd(param, rows) {
  return rows.length < Math.min(param.max ?? MAX, MAX);
}

function nextId(rows) {
  return String(Math.max(0, ...rows.map((row) => Number(row.id)).filter(Number.isFinite)) + 1);
}

// A new row's cell: the column's default, or empty; a choice's first one where it has none (the server says "" then, web node-types).
function newCell({ kind, choices, default: given = "" }) {
  const isThere = kind !== "choice" || choices.some(({ value }) => value === given);
  return isThere ? given : choices[0].value;
}

export function addRowOf(param, rows) {
  if (!canAdd(param, rows)) return rows;
  const row = Object.fromEntries(param.columns.map((column) => [column.name, newCell(column)]));
  return [...rows, param.ids ? { id: nextId(rows), ...row } : row];
}
