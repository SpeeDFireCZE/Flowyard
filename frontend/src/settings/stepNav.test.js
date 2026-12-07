// SPDX-License-Identifier: AGPL-3.0-or-later
// The step window's Alt+arrows go to the previous or next step (the owner, 7. 12.), but never from a field: there
// Option+arrow moves the cursor by a word on a Mac (review of 7. 12.).
import { expect, test } from "vitest";
import { stepKey } from "./stepNav.js";

const on = (target, key, more = {}) => ({ key, altKey: true, ctrlKey: false, metaKey: false, target, ...more });
const button = { tagName: "BUTTON", isContentEditable: false };

test("Alt+arrows go to a side from the window", () => {
  expect(stepKey(on(button, "ArrowLeft"))).toBe("before");
  expect(stepKey(on(button, "ArrowRight"))).toBe("after");
  expect(stepKey(on(button, "ArrowUp"))).toBeNull();
  expect(stepKey(on(button, "ArrowLeft", { altKey: false }))).toBeNull();
  expect(stepKey(on(button, "ArrowLeft", { metaKey: true }))).toBeNull();
});

test("never from a field one types into", () => {
  for (const tagName of ["INPUT", "TEXTAREA", "SELECT"]) {
    expect(stepKey(on({ tagName, isContentEditable: false }, "ArrowLeft"))).toBeNull();
  }
  expect(stepKey(on({ tagName: "DIV", isContentEditable: true }, "ArrowRight"))).toBeNull();  // a code editor
  expect(stepKey(on({ tagName: "INPUT", type: "checkbox", isContentEditable: false }, "ArrowRight"))).toBe("after");
});
