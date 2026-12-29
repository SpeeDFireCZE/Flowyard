// SPDX-License-Identifier: AGPL-3.0-or-later
// The groups of a step's conditions (plan 94), as pure rules: a row says its group by a number, one of the first says nothing. The rows of a
// group stand together, and the groups are numbered from one without a hole: one without a condition is none.
import { removeRow } from "./fields.js";

export const groupOf = (row) => row?.group ?? 1;

// [{group, rows: [[the row's place, the row], …]}, …], by their numbers
export function groupsOf(rows) {
  const numbers = [...new Set(rows.map(groupOf))].sort((one, other) => one - other);
  return numbers.map((group) => ({ group, rows: [...rows.entries()].filter(([, row]) => groupOf(row) === group) }));
}

export function tidied(rows) {
  return groupsOf(rows).flatMap(({ rows: some }, at) => some.map(([, { group: _was, ...row }]) => (at ? { ...row, group: at + 1 } : row)));
}

const stays = (rows, place, row) => place < rows.length && groupOf(rows[place]) === groupOf(row);

// The rows with this one at the place: where it stands, at the end of another group, or, one past the last place, a new one.
export function placed(rows, place, row) {
  return tidied(stays(rows, place, row) ? rows.map((one, at) => (at === place ? row : one)) : [...removeRow(rows, place), row]);
}

// And where it stands then
export function placeOf(rows, place, row) {
  return stays(rows, place, row) ? place : removeRow(rows, place).filter((one) => groupOf(one) <= groupOf(row)).length;
}

export const without = (rows, place) => tidied(removeRow(rows, place));
