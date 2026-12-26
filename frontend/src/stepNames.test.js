// SPDX-License-Identifier: AGPL-3.0-or-later
// A renamed step takes the expressions that read it with it; the server reads the same cases (tests/test_workflow_drafts.py).
import { expect, test } from "vitest";
import { parseExact } from "./exact.js";
import CASES from "./stepNames.cases.json";
import { paramsRenamed, reads, renamedIn } from "./stepNames.js";

const NAMES = new Map([[CASES.from, CASES.to]]);

test.each(CASES.cases)("%s", (text, code, names, after) => {
  expect(renamedIn(text, NAMES, code)).toBe(after);
  const all = new Set(names);
  expect(reads({ type: code ? "code" : "set", params: { code: text } }, all)).toBe(names.length > 0);
});

test("two names change places in one go, at any depth, and only Code's own field is JavaScript", () => {
  const swapped = new Map([["A", "B"], ["B", "A"]]);
  const params = { fields: [{ name: "x", value: '{{ steps["A"][0].x ~ steps["B"][0].x }}' }], body: { deep: ['{{ steps.A }}'] },
    code: 'steps["A"]', count: 3, none: null };
  expect(paramsRenamed({ type: "set", params }, swapped)).toEqual({ ...params,
    fields: [{ name: "x", value: '{{ steps["B"][0].x ~ steps["A"][0].x }}' }], body: { deep: ['{{ steps["B"] }}'] } });
  expect(paramsRenamed({ type: "code", params }, swapped).code).toBe('steps["B"]');
});

test("a long number of any step keeps its digits", () => {
  const params = '{"body":{"account":90071992547409931,"list":[12345678901234567890,"{{ steps.A[0].id }}"]}}';
  expect(JSON.stringify(paramsRenamed({ type: "httpRequest", params: parseExact(params) }, new Map([["A", "B"]]))))
    .toBe(params.replace("steps.A", 'steps[\\"B\\"]'));
});

test("a text without end takes time with its length", () => {
  const began = performance.now();
  for (const text of ["{{".repeat(200000), 'steps["'.repeat(100000), `steps["${"\\".repeat(200001)}`, "steps   ".repeat(50000),
    '{{ ( \\" }}'.repeat(50000) + '"', "{{ (((( ".repeat(50000) + "}}", ".".repeat(300000)]) {
    renamedIn(`{{ ${text}`, NAMES);
    renamedIn(text, NAMES, true);
  }
  expect(performance.now() - began).toBeLessThan(2000);
});
