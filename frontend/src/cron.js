// SPDX-License-Identifier: AGPL-3.0-or-later
// A cron of the step Schedule in the editor (plan 63): read only to light the builder's buttons and written back in
// its shortest form. The server's flowyard/cron.py counts the slots; both read the cases of cron.cases.json alike.
// Values are in cron's own numbering (Sunday 0).
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
export const ROWS = [
  { name: "minute", low: 0, high: 59 },
  { name: "hour", low: 0, high: 23 },
  { name: "day", low: 1, high: 31 },
  { name: "month", low: 1, high: 12, names: MONTHS },
  { name: "weekday", low: 0, high: 6, names: WEEKDAYS },  // 7 is read as Sunday too
];
const WEEKDAY_ROW = 4;
const SHORTHANDS = { "@hourly": "0 * * * *", "@daily": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *",
  "@yearly": "0 0 1 1 *" };
const ITEM = /^(\*|[0-9a-z]+(?:-[0-9a-z]+)?)(?:\/([0-9]+))?$/;
const MAX_LENGTH = 200;

// Numbers from low to high (both in), every step.
export function range(low, high, step = 1) {
  return Array.from({ length: Math.floor((high - low) / step) + 1 }, (_, at) => low + at * step);
}

function value(token, row, highest) {
  let number = null;
  if (/^[0-9]+$/.test(token)) number = Number(token);
  else if (row.names?.includes(token)) number = row.low + row.names.indexOf(token);
  return number !== null && number >= row.low && number <= highest ? number : null;
}

function part(text, index) {
  const row = ROWS[index];
  const weekdays = index === WEEKDAY_ROW;
  const highest = weekdays ? 7 : row.high;
  const values = new Set();
  for (const item of text.split(",")) {
    const found = ITEM.exec(item);
    if (!found) return null;
    const [, body, stepText] = found;
    const step = stepText === undefined ? 1 : Number(stepText);
    let first;
    let last;
    if (body === "*") {
      [first, last] = [row.low, highest];
    } else if (body.includes("-")) {
      const [start, end] = body.split("-");
      [first, last] = [value(start, row, highest), value(end, row, highest)];
    } else {
      first = value(body, row, highest);
      last = stepText === undefined ? first : highest;
    }
    if (first === null || last === null || step < 1 || first > last) return null;
    for (let number = first; number <= last; number += step) values.add(weekdays && number === 7 ? 0 : number);
  }
  return values;
}

// {ok: true, rows: [Set ×5]} or {ok: false}.
export function readCron(text) {
  let clean = String(text ?? "").trim().toLowerCase();
  if (clean.length > MAX_LENGTH) return { ok: false };
  clean = SHORTHANDS[clean] ?? clean;
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length !== 5) return { ok: false };
  const rows = parts.map(part);
  return rows.includes(null) ? { ok: false } : { ok: true, rows };
}

// Whether a row leaves out a value of its range (a row written in full is as `*`).
export function restricted(values, index) {
  const row = ROWS[index];
  return values.size > 0 && values.size < row.high - row.low + 1;
}

// A row's text: `*` for all (or none); minutes and hours every Nth from 0 as `*/N` (days and months are clearer as
// numbers: Saturday and Sunday read `0,6`, not `*/6`); else ranges of three or more and numbers.
export function writeRow(values, index) {
  if (!restricted(values, index)) return "*";
  const row = ROWS[index];
  const sorted = [...values].sort((a, b) => a - b);
  const step = sorted.length > 1 ? sorted[1] - sorted[0] : 0;
  if (index < 2 && step > 1 && sorted.join() === range(row.low, row.high, step).join()) return `*/${step}`;
  return runsOf(sorted).map((run) => (run.length >= 3 ? `${run[0]}-${run.at(-1)}` : run.join(","))).join(",");
}

// Sorted numbers in runs of consecutive ones: [1, 2, 3, 5] is [[1, 2, 3], [5]].
function runsOf(sorted) {
  const runs = [];
  for (const number of sorted) {
    const run = runs.at(-1);
    if (run && number === run.at(-1) + 1) run.push(number);
    else runs.push([number]);
  }
  return runs;
}

export function writeCron(rows) {
  return rows.map((values, index) => writeRow(values, index)).join(" ");
}

// The canvas's second line of a step: a Schedule by cron shows its cron.
export function scheduleLabel(node, type) {
  if (node?.type === "scheduleTrigger" && node.params?.mode === "cron" && node.params.cron) {
    return `${type.label}: ${String(node.params.cron).trim()}`;
  }
  return type.label;
}
