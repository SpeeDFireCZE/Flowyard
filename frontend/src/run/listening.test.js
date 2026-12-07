// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { listenedWith } from "./listening.js";

describe("listening again after an edit (review of plan 26, I1)", () => {
  test("keeps up to the step without it", () => {
    expect(listenedWith({ node: "w", until: "x", stopAt: "s", stopBefore: true })).toEqual(["w", "s", true]);
    expect(listenedWith({ node: "w", until: "x", stopAt: "s" })).toEqual(["w", "s", false]);
    expect(listenedWith({ node: "w", until: "x" })).toEqual(["w", null, false]);
  });
});
