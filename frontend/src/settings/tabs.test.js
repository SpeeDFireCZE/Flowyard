// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { openingTab, outputLine } from "./tabs.js";

test("the window opens the tab that holds the problem of the last save", () => {
  expect(openingTab([], true)).toBe("parameters");
  expect(openingTab([{ field: "url" }], true)).toBe("parameters");
  expect(openingTab([{ field: "retry" }], true)).toBe("settings");
  expect(openingTab([{ field: "on_error" }, { field: null }], true)).toBe("settings");
  expect(openingTab([{ field: "retry" }, { field: "url" }], true)).toBe("parameters"); // the parameters first
  expect(openingTab([{ field: "retry" }], false)).toBe("parameters"); // a trigger has no tab Settings
});

test("the output says how the step ended and how many items it gave", () => {
  expect(outputLine({ status: "success", output_counts: { main: 3 } })).toEqual({ kind: "ok", text: "Done · 3 item" });
  expect(outputLine({ status: "error", output_counts: { main: 0 } })).toEqual({ kind: "danger", text: "Failed" });
  expect(outputLine({ status: "skipped", output_counts: {} })).toEqual({ kind: "muted", text: "Skipped" });
  expect(outputLine(null)).toEqual({ kind: "muted", text: "Not reached" });
});
