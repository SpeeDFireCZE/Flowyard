// SPDX-License-Identifier: AGPL-3.0-or-later
// What an answer of Save means to the editor (design of the editor, E4).
import { describe, expect, test } from "vitest";
import { byStep, interpret } from "./saving.js";

describe("saving", () => {
  test("each answer", () => {
    expect(interpret(200, { version: 3, warnings: [] })).toEqual({ ok: true, version: 3, warnings: [] });
    expect(interpret(409, { error: "conflict", newer: 4, saved_by: "Mia", saved_at: "t" }))
      .toEqual({ conflict: { newer: 4, savedBy: "Mia", savedAt: "t" } });
    const problems = [{ node_id: "a", field: "url", message: "Fill this in." }, { node_id: null, field: null, message: "x" }];
    expect(interpret(422, { error: "invalid", problems })).toEqual({ problems });
    expect(interpret(500, {})).toEqual({ failed: true });
  });

  test("problems by step, and those of the whole workflow apart", () => {
    const found = byStep([{ node_id: "a", field: "url", message: "Fill this in." },
      { node_id: "a", field: null, message: "Odd." }, { node_id: null, field: null, message: "No trigger." }]);
    expect(found.steps).toEqual({ a: [{ field: "url", message: "Fill this in." }, { field: null, message: "Odd." }] });
    expect(found.workflow).toEqual(["No trigger."]);
  });
});
