// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 63: the editor reads a cron only to light its buttons, by the same cases as the server (cron.cases.json).
import { describe, expect, test } from "vitest";
import cases from "./cron.cases.json";
import { readCron, restricted, scheduleLabel, writeCron, writeRow } from "./cron.js";

const sorted = (row) => [...row].sort((a, b) => a - b);

describe("the editor reads cron as the server does (shared cases)", () => {
  test.each(cases.read)("$text", ({ text, rows }) => {
    const found = readCron(text);
    expect(found.ok).toBe(true);
    expect(found.rows.map(sorted)).toEqual(rows);
  });
  test.each(cases.refused)("refused: %s", (text) => expect(readCron(text).ok).toBe(false));
});

test("rows are written in their shortest form", () => {
  expect(writeRow(new Set(Array.from({ length: 60 }, (_, i) => i)), 0)).toBe("*");
  expect(writeRow(new Set([0, 15, 30, 45]), 0)).toBe("*/15");
  expect(writeRow(new Set([7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18]), 1)).toBe("7-18");
  expect(writeRow(new Set([1, 2, 3, 4, 5]), 4)).toBe("1-5");
  expect(writeRow(new Set([0, 6]), 4)).toBe("0,6");
  expect(writeRow(new Set([1, 2, 5]), 2)).toBe("1,2,5");
  expect(writeRow(new Set([0, 30]), 0)).toBe("*/30");
  expect(writeRow(new Set([0, 6, 12, 18]), 1)).toBe("*/6");
  expect(writeRow(new Set([1, 8, 15, 22, 29]), 2)).toBe("1,8,15,22,29");
  expect(writeRow(new Set([0, 1, 2, 3, 4, 5, 6]), 4)).toBe("*");
  expect(writeRow(new Set(), 1)).toBe("*");  // a row left empty runs at every value
  expect(writeCron(readCron("* 7-18 * * 1-5").rows)).toBe("* 7-18 * * 1-5");
  expect(writeCron(readCron("0 8 * * mon-fri").rows)).toBe("0 8 * * 1-5");
  expect(writeCron(readCron("0 8 * * 7").rows)).toBe("0 8 * * 0");
});

test("a part written in full is not restricted", () => {
  expect(restricted(readCron("0 8 1-31 * *").rows[2], 2)).toBe(false);
  expect(restricted(readCron("0 8 1-7 * *").rows[2], 2)).toBe(true);
  expect(restricted(readCron("0 8 * * 1-7").rows[4], 4)).toBe(false);
});

test("the canvas names a schedule by its cron", () => {
  const type = { label: "Schedule" };
  expect(scheduleLabel({ type: "scheduleTrigger", params: { mode: "cron", cron: "0 8 * * 1-5" } }, type))
    .toBe("Schedule: 0 8 * * 1-5");
  expect(scheduleLabel({ type: "scheduleTrigger", params: { mode: "at" } }, type)).toBe("Schedule");
  expect(scheduleLabel({ type: "set", params: {} }, { label: "Set" })).toBe("Set");
});
