// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { lines } from "./mailLooks.js";

describe("the looks of Email received (TODO, 3. 12.)", () => {
  test("a look that went, one that failed, one not made yet; an environment that does not look is left out", () => {
    const found = lines({
      production: { last_look_at: "2026-12-03T08:00:00+00:00", problem: null, next_look_at: "2026-12-03T08:05:00+00:00" },
      uat: { last_look_at: "2026-12-03T08:00:00+00:00", problem: "Sign-in refused", next_look_at: "2026-12-03T08:05:00+00:00" },
    });
    expect(found.map((one) => [one.environment, one.failed])).toEqual([["production", false], ["uat", true]]);
    expect(found[1].text).toContain("Sign-in refused");
    expect(lines({ uat: { last_look_at: null, problem: null, next_look_at: "2026-12-03T08:05:00+00:00" } })[0].text)
      .toContain("No look yet");
    expect(lines({})).toEqual([]);
  });
});
