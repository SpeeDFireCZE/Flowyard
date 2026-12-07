// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { FIT, TIDY } from "./icons.js";

describe("the canvas's corner icons (the owner, 5. 12.)", () => {
  test("Tidy up is a broom, not four boxes", () => {
    expect(TIDY).toMatch(/^M12 2\.5v8/); // the handle, then the bristles
    expect(TIDY).not.toContain("h6v6");
  });

  test("Fit to view aims at the middle, not the corners of a full screen", () => {
    expect(FIT).not.toMatch(/M4 9V4h5/);
    expect(FIT).toContain("a5.5 5.5 0 1 0"); // a ring with a mark in its middle
  });
});
