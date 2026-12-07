// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { STEP_ICONS, iconOf } from "./stepIcons.js";

describe("a step's icon (the review of the GUI, 4. 12.)", () => {
  test("each kind of step has its own; an unknown one its group's", () => {
    expect(iconOf("ai", "action")).toBe(STEP_ICONS.ai);
    expect(iconOf("sendEmail", "action")).not.toBe(iconOf("httpRequest", "action"));
    expect(iconOf("nothingKnown", "logic")).toBe(iconOf("nothingElse", "logic"));
    expect(iconOf("nothingKnown", "nowhere")).toBeTruthy();
  });
});
