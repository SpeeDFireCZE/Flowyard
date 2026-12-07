// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { peopleValue, waitingOf } from "./approval.js";

describe("a run waiting for an approval (plan 35)", () => {
  test("waitingOf gives the step and whether the viewer may answer", () => {
    expect(waitingOf({ status: "success" })).toBe(null);
    expect(waitingOf({ status: "waiting", approval: null })).toBe(null);
    expect(waitingOf({ status: "waiting", approval: { step: "Approve", may_answer: true, comment_on: false } }))
      .toEqual({ step: "Approve", mayAnswer: true, commentOn: false });
    expect(waitingOf({ status: "waiting", approval: { step: "Approve" } }))
      .toEqual({ step: "Approve", mayAnswer: false, commentOn: false });
  });

  test("peopleValue keeps users and groups in order, once each", () => {
    expect(peopleValue(["user-3", "group-2", "user-3", "nobody", 7, "group-2"])).toEqual(["user-3", "group-2"]);
    expect(peopleValue(undefined)).toEqual([]);
  });
});
