// SPDX-License-Identifier: AGPL-3.0-or-later
// What an answer of Save means to the editor (design of the editor, E4).
import { describe, expect, test } from "vitest";
import { NOTHING_SAID, byStep, interpret, onlyTheSaves, problemsOf, saidOf, whyRefused } from "./saving.js";

describe("saving", () => {
  test("each answer", () => {
    expect(interpret(200, { version: 3, warnings: [], uat_on: true, production_on: false }))
      .toEqual({ ok: true, version: 3, warnings: [], uatOn: true, productionOn: false });
    expect(interpret(409, { error: "conflict", newer: 4, saved_by: "Mia", saved_at: "t" }))
      .toEqual({ conflict: { newer: 4, savedBy: "Mia", savedAt: "t" } });
    const problems = [{ node_id: "a", field: "url", message: "Fill this in." }, { node_id: null, field: null, message: "x" }];
    expect(interpret(422, { error: "invalid", problems })).toEqual({ problems });
    expect(interpret(422, { error: "credentials", problems })).toEqual({ credentials: problems });  // to be asked about (plan 87)
    expect(interpret(500, {})).toEqual({});
  });

  test("problems by step, and those of the whole workflow apart", () => {
    const found = byStep([{ node_id: "a", field: "url", message: "Fill this in." },
      { node_id: "a", field: null, message: "Odd." }, { node_id: null, field: null, message: "No trigger." }]);
    expect(found.steps).toEqual({ a: [{ field: "url", message: "Fill this in." }, { field: null, message: "Odd." }] });
    expect(found.workflow).toEqual(["No trigger."]);
  });

  test("a refusal says what helps, never only to try again (audit of 24. 12. 2026, area A12)", () => {
    const said = [0, 401, 403, 404, 413, 500].map((status) => whyRefused(status, status === 403 ? { message: "No right." } : {}));
    expect(new Set(said).size).toBe(6);
    expect(said[1]).toMatch("Sign in in another window");
    expect(said[2]).toBe("No right.");
  });

  test("what a save said of a step holds until the step is changed; what the check says too goes with the check", () => {
    const node = (id, url, position = [0, 0]) => ({ id, name: id, position, params: { url } });
    const problem = (id, message) => ({ node_id: id, field: "url", message });
    const sent = JSON.stringify({ nodes: [node("a", ""), node("b", "/x")] });
    const said = saidOf([problem("a", "Fill this in."), problem("b", "Taken.")], sent);
    const messages = (one, ...checks) => problemsOf(one, said, ...checks).map((found) => found.message);
    const checked = byStep([problem("a", "Fill this in.")]);
    expect(messages(node("a", "", [50, 9]), checked)).toEqual(["Fill this in."]);  // moved only; said once
    expect(messages(node("a", "https://x"), byStep([]))).toEqual([]);  // filled in
    expect(messages(node("b", "/y"))).toEqual([]);
    const own = onlyTheSaves(said, checked);
    expect([own.steps.a, own.steps.b.length]).toEqual([[], 1]);  // mended elsewhere: the next check no longer says it
    expect(problemsOf(node("b", "/x"), own, byStep([])).map((found) => found.message)).toEqual(["Taken."]);
    expect(problemsOf(node("b", "/x"), NOTHING_SAID, byStep([]))).toEqual([]);
  });
});
