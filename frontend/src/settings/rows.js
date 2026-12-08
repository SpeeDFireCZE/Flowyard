// SPDX-License-Identifier: AGPL-3.0-or-later
// A param of rows (plan 66: Sort's order, Summarize's sums, Switch's cases, the SQL steps' parameters): rows added,
// removed and moved, each a new list. A param with ids (Switch) gives a new row the next free number as its id: the
// id is the case's output, so it never changes when rows around it are added, removed or moved.
// A row removed and a cell set: as for the window's other rows (fields.js).
export { removeRow as removeRowAt, setRow as setCell } from "./fields.js";

const MAX = 200;

export function canAdd(param, rows) {
  return (rows || []).length < Math.min(param.max ?? MAX, MAX);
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
  const list = rows || [];
  if (!canAdd(param, list)) return list;
  const row = Object.fromEntries(param.columns.map((column) => [column.name, newCell(column)]));
  return [...list, param.ids ? { id: nextId(list), ...row } : row];
}

// The row at `index` moved by `step` (-1 up, 1 down); at an end, the rows as they were.
export function moveRow(rows, index, step) {
  const to = index + step;
  if (to < 0 || to >= rows.length) return rows;
  const moved = [...rows];
  [moved[index], moved[to]] = [moved[to], moved[index]];
  return moved;
}
