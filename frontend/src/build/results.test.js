// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { fitting, latest, standing } from "./results.js";

const said = (result) => ({ result, kind: "text", error: null });
const wrong = (error) => ({ result: null, kind: null, error });

const answered = (texts, results, more = {}) => ({ line: 1, item: 0, said: new Map(texts.map((text, at) => [text, results[at]])), stages: results, ...more });

it("each stage of a value with what was said of that very text", () => {
  const answer = answered(["a", "a|b"], [said("1"), said("2")]);
  expect(standing(["a", "a|b"], 1, 0, answer)).toEqual({ shown: [{ result: said("1"), waiting: false }, { result: said("2"), waiting: false }], failedAt: -1 });
});

it("the change that failed was removed: its mistake goes with it (the window vanished, with all that was in it)", () => {
  const answer = answered(["a", "a|b"], [said("1"), wrong("no number")]);
  expect(standing(["a", "a|b"], 1, 0, answer).failedAt).toBe(1);
  expect(standing(["a"], 1, 0, answer)).toEqual({ shown: [{ result: said("1"), waiting: false }], failedAt: -1 });
  // another one in its place: nothing is known of it yet
  expect(standing(["a", "a|c"], 1, 0, answer)).toEqual({ shown: [{ result: said("1"), waiting: false }, { result: null, waiting: true }], failedAt: -1 });
});

it("while a newer one is asked for, the last one stands there, of the same line", () => {
  const answer = answered(["a", "a|b"], [said("1"), said("2")]);
  expect(standing(["a", "a|c"], 1, 0, answer).shown[1]).toEqual({ result: said("2"), waiting: true });
  expect(standing(["a", "a|b"], 1, 1, answer).shown).toEqual([{ result: said("1"), waiting: true }, { result: said("2"), waiting: true }]); // of another item
  expect(standing(["x"], 1, 0, answered([], []))).toEqual({ shown: [{ result: null, waiting: true }], failedAt: -1 });
  expect(standing(["c", "c|d"], 2, 0, answer).shown).toEqual([{ result: null, waiting: true }, { result: null, waiting: true }]); // another value of the text was opened
  expect(standing(["a", "a|d"], 2, 0, answer).shown[0]).toEqual({ result: said("1"), waiting: false }); // of a text that was asked for it is known
});

it("what was said of a condition, or of the whole, stands; until then the last there was, unless that was a mistake", () => {
  expect(latest(said("2"), said("1"))).toEqual({ result: said("2"), waiting: false });
  expect(latest(null, said("1"))).toEqual({ result: said("1"), waiting: true });
  for (const last of [null, undefined, wrong("no")]) expect(latest(null, last)).toEqual({ result: null, waiting: true });
});

it("behind a mistake nothing stands", () => {
  const answer = answered(["a", "b", "c"], [said("1"), wrong("no"), wrong("no")]);
  expect(standing(["a", "b", "c"], 1, 0, answer)).toEqual({ shown: [{ result: said("1"), waiting: false }, { result: wrong("no"), waiting: false }], failedAt: 1 });
});

it("asks for the last stages that fit in one call, for the last one whatever it is", () => {
  expect(fitting(["a", "b"])).toEqual(["a", "b"]);
  expect(fitting([])).toEqual([]);
  const long = "x".repeat(15_000);
  expect(fitting([long, `${long}1`, `${long}2`])).toEqual([`${long}1`, `${long}2`]); // a text of one's own, changed twice: 45 000 letters
  expect(fitting(["a", "x".repeat(39_999)])).toEqual(["x".repeat(39_999)]);
  expect(fitting(["a", "x".repeat(39_997)])).toHaveLength(2);
  expect(fitting(["a", "x".repeat(50_000)])).toEqual(["x".repeat(50_000)]); // the server says why not
  // beside a condition, whose sides count too
  expect(fitting(["a", long, `${long}1`], { left: `${long}1`, operator: "equals", right: "5" })).toEqual([`${long}1`]);
  expect(fitting(["a", "b"], { left: "b", operator: "equals", right: "5" })).toEqual(["a", "b"]);
});
