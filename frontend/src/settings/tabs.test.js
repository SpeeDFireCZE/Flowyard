// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { openingTab, outputLine } from "./tabs.js";

const t = (key, values = {}) => Object.entries(values).reduce((text, [name, value]) => text.replace(`{${name}}`, value),
  key.split("#")[0]);
const tn = (key, count) => `${count} ${count === 1 ? "item" : "items"}`;

test("the window opens the tab that holds the problem of the last save", () => {
  expect(openingTab([])).toBe("parameters");
  expect(openingTab([{ field: "url" }])).toBe("parameters");
  expect(openingTab([{ field: "retry" }])).toBe("settings");
  expect(openingTab([{ field: "on_error" }, { field: null }])).toBe("settings");
  expect(openingTab([{ field: "retry" }, { field: "url" }])).toBe("parameters"); // the parameters first
  expect(openingTab([{ field: "retry" }], false)).toBe("parameters"); // a trigger has no tab Settings
});

test("the output says how the step ended and how many items it gave", () => {
  expect(outputLine({ status: "success", output_counts: { main: 3 } }, t, tn)).toEqual({ kind: "ok", text: "Done · 3 items" });
  expect(outputLine({ status: "error", output_counts: { main: 0 } }, t, tn)).toEqual({ kind: "danger", text: "Failed" });
  expect(outputLine({ status: "skipped", output_counts: {} }, t, tn)).toEqual({ kind: "muted", text: "Skipped" });
  expect(outputLine(null, t, tn)).toEqual({ kind: "muted", text: "Not reached" });
});
