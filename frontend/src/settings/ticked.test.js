// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { PERSON, VARIABLE, onceEach, ticked } from "./ticked.js";

test("the names and the people a step keeps: those that are one, in order, each once", () => {
  expect(onceEach(["limit", "region", "limit", "no spaces", 7, "_x"], VARIABLE)).toEqual(["limit", "region", "_x"]);
  expect(onceEach(["user-3", "group-2", "user-3", "nobody", 7, "group-2"], PERSON)).toEqual(["user-3", "group-2"]);
  expect(onceEach(undefined, PERSON)).toEqual([]);
});

test("ticked adds or takes away, a whole group at once", () => {
  expect(ticked(["a"], ["b"], true)).toEqual(["a", "b"]);
  expect(ticked(["a", "b"], ["a"], false)).toEqual(["b"]);
  expect(ticked(["a"], ["a", "c"], true)).toEqual(["a", "c"]);
  expect(ticked(["a", "b", "c"], ["a", "c"], false)).toEqual(["b"]);
});
