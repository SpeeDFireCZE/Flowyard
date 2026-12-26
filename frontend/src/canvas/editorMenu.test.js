// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 62 (the owner, 8. 12.): the right button (or a long press) opens the editor's menu.
import { afterEach, expect, test, vi } from "vitest";
import { longPress, menuItems } from "./editorMenu.js";

afterEach(() => vi.useRealTimers());

test("the items by what was clicked; none for one who only reads", () => {
  expect(menuItems({ kind: "canvas" }, false).map((one) => one.action)).toEqual(["add-note"]);
  expect(menuItems({ kind: "step", id: "a", packable: false }, false).map((one) => one.action)).toEqual(["add-note"]);
  expect(menuItems({ kind: "step", id: "a", packable: true }, false).map((one) => one.action)).toEqual(["add-note", "pack"]);
  expect(menuItems({ kind: "note", id: "n1" }, false).map((one) => one.action)).toEqual(["edit-note", "remove-note"]);
  expect(menuItems({ kind: "canvas" }, true)).toEqual([]);
  expect(menuItems({ kind: "note", id: "n1" }, true)).toEqual([]);
});

test("a long press fires after half a second held still, not when moved or lifted before", () => {
  vi.useFakeTimers();
  const fired = [];
  const press = longPress((event) => fired.push(event.clientX));
  press.down({ clientX: 10, clientY: 10 });
  vi.advanceTimersByTime(499);
  expect(fired).toEqual([]);
  vi.advanceTimersByTime(1);
  expect(fired).toEqual([10]);
  press.down({ clientX: 10, clientY: 10 });
  press.move({ clientX: 19, clientY: 10 });  // 9 px: a drag, not a press
  vi.advanceTimersByTime(600);
  press.down({ clientX: 10, clientY: 10 });
  press.up();
  vi.advanceTimersByTime(600);
  expect(fired).toEqual([10]);
  press.down({ clientX: 30, clientY: 30 });
  press.move({ clientX: 35, clientY: 33 });  // a few px of a finger: still a press
  vi.advanceTimersByTime(500);
  expect(fired).toEqual([10, 30]);
});
