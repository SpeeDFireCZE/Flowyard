// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { locationOfTab, tabFromLocation } from "./address.js";

test("the address says the tab and the run, and back", () => {
  expect(tabFromLocation({ pathname: "/workflows/7/editor", search: "" })).toEqual({ tab: "edit", run: null });
  expect(tabFromLocation({ pathname: "/workflows/7/editor", search: "?runs=1" })).toEqual({ tab: "runs", run: null });
  expect(tabFromLocation({ pathname: "/workflows/7/editor", search: "?run=42" })).toEqual({ tab: "runs", run: 42 });
  expect(tabFromLocation({ pathname: "/workflows/7/runs/42", search: "?step=d" })).toEqual({ tab: "runs", run: 42 });
  expect(tabFromLocation({ pathname: "/workflows/7/editor", search: "?run=abc" })).toEqual({ tab: "runs", run: null });
  expect(locationOfTab("7", { tab: "edit", run: null })).toBe("/workflows/7/editor");
  expect(locationOfTab("7", { tab: "runs", run: null })).toBe("/workflows/7/editor?runs=1");
  expect(locationOfTab("7", { tab: "runs", run: 42 })).toBe("/workflows/7/editor?run=42");
});

describe("the embedded tab Runs (plan 28c)", () => {
  test("embed=1 is the tab Runs and keeps embed in its addresses", () => {
    expect(tabFromLocation({ pathname: "/workflows/4/editor", search: "?embed=1" })).toEqual({ tab: "runs", run: null });
    expect(tabFromLocation({ pathname: "/workflows/4/editor", search: "?run=9&embed=1" })).toEqual({ tab: "runs", run: 9 });
    expect(locationOfTab(4, { tab: "runs", run: 9 }, true)).toBe("/workflows/4/editor?run=9&embed=1");
    expect(locationOfTab(4, { tab: "runs", run: null }, true)).toBe("/workflows/4/editor?runs=1&embed=1");
    expect(locationOfTab(4, { tab: "edit", run: null }, true)).toBe("/workflows/4/editor?runs=1&embed=1");
    expect(locationOfTab(4, { tab: "runs", run: 9 })).toBe("/workflows/4/editor?run=9");
  });
});
