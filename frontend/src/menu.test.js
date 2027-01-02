// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { leavesMenu, nextItem, pressedOnce } from "./menu.js";

test("the focus closes the Save menu only when it moves outside it, not when it goes nowhere (review I-1)", () => {
  const inside = { name: "item" };
  const menu = { contains: (element) => element === inside };
  expect(leavesMenu(menu, { name: "elsewhere" })).toBe(true);
  expect(leavesMenu(menu, inside)).toBe(false);
  expect(leavesMenu(menu, null)).toBe(false); // Safari and Firefox on macOS: a clicked button takes no focus
  expect(leavesMenu(null, { name: "elsewhere" })).toBe(true);
});

test("Safari gives the focus to what holds the menu when a button in it is pressed, and the menu stays for the click (review of plan 99)", () => {
  const menu = { contains: () => false };
  expect(leavesMenu(menu, { contains: (element) => element === menu })).toBe(false);
  expect(leavesMenu(menu, { contains: () => false })).toBe(true);
});

test("a key held down presses once", () => {
  const stopped = [];
  const press = (repeat) => pressedOnce({ repeat, preventDefault: () => stopped.push(repeat) });
  press(false);
  press(true);
  expect(stopped).toEqual([true]);
});

test("the arrows, Home and End move along the menu's items, round at its ends (review minor 3)", () => {
  expect(nextItem(0, 2, "ArrowDown")).toBe(1);
  expect(nextItem(1, 2, "ArrowDown")).toBe(0);
  expect(nextItem(0, 2, "ArrowUp")).toBe(1);
  expect(nextItem(1, 3, "Home")).toBe(0);
  expect(nextItem(0, 3, "End")).toBe(2);
  expect(nextItem(-1, 2, "ArrowDown")).toBe(0); // the focus not on an item yet
  expect(nextItem(0, 2, "Enter")).toBe(null);
});
