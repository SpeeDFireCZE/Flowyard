// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { namesValue, ticked } from "./variables.js";

describe("the project's variables in a step (plan 36)", () => {
  test("namesValue keeps valid names once each, in order", () => {
    expect(namesValue(["limit", "region", "limit", "no spaces", 7, "_x"])).toEqual(["limit", "region", "_x"]);
    expect(namesValue(undefined)).toEqual([]);
  });

  test("ticked adds or takes a name away", () => {
    expect(ticked(["a"], "b", true)).toEqual(["a", "b"]);
    expect(ticked(["a", "b"], "a", false)).toEqual(["b"]);
    expect(ticked(["a"], "a", true)).toEqual(["a"]);
  });
});
