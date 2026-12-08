// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 64: the sample under Date and time's pattern; the server reads the same cases (tests/test_date_pattern_cases.py).
import { expect, test } from "vitest";
import CASES from "./datePattern.cases.json";
import { patternSample } from "./datePattern.js";

const WHEN = new Date(CASES.date);

test.each(CASES.cases)("%s in %s", (pattern, zone, expected) => {
  expect(patternSample(pattern, WHEN, zone)).toBe(expected);
});

test("no sample for an empty pattern or an expression; an unknown zone is UTC", () => {
  expect(patternSample("", WHEN, "UTC")).toBeNull();
  expect(patternSample("{{ json.pattern }}", WHEN, "UTC")).toBeNull();
  expect(patternSample("HH:mm", WHEN, "Nowhere/Never")).toBe("06:05");
});
