// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { STEP_ICONS, iconOf, sectionIcon } from "./stepIcons.js";

describe("a step's icon (the review of the GUI, 4. 12.)", () => {
  test("each kind of step has its own; an unknown one its group's", () => {
    expect(iconOf("ai", "action")).toBe(STEP_ICONS.ai);
    expect(iconOf("sendEmail", "action")).not.toBe(iconOf("httpRequest", "action"));
    expect(iconOf("nothingKnown", "logic")).toBe(iconOf("nothingElse", "logic"));
    expect(iconOf("nothingKnown", "nowhere")).toBeTruthy();
  });
});

test("each section of the store has a drawing of Flowyard's own, an unknown one the action's (plan 72)", () => {
  const unknown = iconOf("x", "action");
  // not the unknown one's: a section missing from SECTION_ICONS would still draw a path
  for (const key of ["flowyard", "jira", "akamai", "discord", "telegram", "email", "ai", "databases", "servers",
    "custom"]) {
    expect(sectionIcon(key), key).not.toBe(unknown);
  }
  expect(sectionIcon("jira")).toBe(STEP_ICONS.jira);
  expect(sectionIcon("flowyard")).toBe("M3 8h18M3 16h18M7 8l10 8");  // the mark of the pages (_icons.html)
  expect(sectionIcon("zulip")).toBe(unknown);
});
