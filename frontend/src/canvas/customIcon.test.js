// SPDX-License-Identifier: AGPL-3.0-or-later
// A custom step (plan 59) takes the icon of the built-in step its file names, or the custom one.
import { describe, expect, test } from "vitest";
import { STEP_ICONS, iconOfType } from "./stepIcons.js";

describe("the icon of a custom step (plan 59)", () => {
  test("a built-in step's icon by its file, the custom one otherwise", () => {
    expect(iconOfType({ type: "custom:a.b@1.0.0", icon: "httpRequest", group: "action" })).toBe(STEP_ICONS.httpRequest);
    expect(iconOfType({ type: "custom:a.b@1.0.0", icon: "custom", group: "action" })).toBe(STEP_ICONS.custom);
    expect(iconOfType({ type: "httpRequest", icon: null, group: "action" })).toBe(STEP_ICONS.httpRequest);
  });
});
