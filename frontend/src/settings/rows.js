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

// A new row's cell: the column's default, else a choice's first choice, else empty.
function newCell(column) {
  const first = column.kind === "choice" ? column.choices?.[0]?.value : undefined;
  return column.default ?? first ?? "";
}

export function addRowOf(param, rows) {
  if (!canAdd(param, rows)) return rows;
  const row = Object.fromEntries(param.columns.map((column) => [column.name, newCell(column)]));
  return [...rows, param.ids ? { id: nextId(rows), ...row } : row];
}
