// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { groupsOf, placed, placeOf, tidied, without } from "./groups.js";

const row = (left, group) => ({ left, operator: "equals", right: "1", ...(group && { group }) });
const told = (rows) => rows.map((one) => `${one.left}${one.group ?? ""}`).join(" ");

it("the conditions by their groups, each with its place", () => {
  expect(groupsOf([row("a"), row("b"), row("c", 2)])).toEqual([{ group: 1, rows: [[0, row("a")], [1, row("b")]] }, { group: 2, rows: [[2, row("c", 2)]] }]);
  expect(groupsOf([row("c", 5), row("a")]).map((one) => one.group)).toEqual([1, 5]); // as an API client may send them
  expect(groupsOf([])).toEqual([]);
});

it("a group stands together, and they are numbered from one; the first says nothing", () => {
  expect(told(tidied([row("c", 4), row("a", 2), row("d", 4), row("b", 2)]))).toBe("a b c2 d2");
  expect(told(tidied([row("a", 3)]))).toBe("a");
  expect(tidied([row("a", 1)])).toEqual([row("a")]);
  expect(tidied([])).toEqual([]);
});

it("a condition is changed where it stands, moved to another group, or put into a new one", () => {
  const rows = [row("a"), row("b"), row("c", 2)];
  expect(told(placed(rows, 0, { ...row("A"), group: 1 }))).toBe("A b c2");
  expect(told(placed(rows, 0, { ...row("a"), group: 2 }))).toBe("b c2 a2");
  expect(told(placed(rows, 1, { ...row("b"), group: 3 }))).toBe("a c2 b3");
  expect(told(placed(rows, 2, { ...row("c"), group: 1 }))).toBe("a b c"); // the last of its group: the group is gone
  // a new one
  expect(told(placed(rows, 3, { ...row("d"), group: 1 }))).toBe("a b d c2");
  expect(told(placed(rows, 3, { ...row("d"), group: 3 }))).toBe("a b c2 d3");
  expect(told(placed([], 0, { ...row("a"), group: 1 }))).toBe("a");
});

it("where it stands then, for the focus", () => {
  const rows = [row("a"), row("b"), row("c", 2), row("d", 3)];
  for (const [place, group] of [[0, 1], [0, 2], [1, 4], [2, 1], [3, 1], [3, 2], [4, 1], [4, 2], [4, 4]]) {
    const one = { ...row("x"), group };
    expect(placed(rows, place, one)[placeOf(rows, place, one)].left).toBe("x");
  }
  expect(placeOf([], 0, row("x"))).toBe(0);
});

it("with its last condition a group is gone, and the ones behind it move up", () => {
  expect(told(without([row("a"), row("b", 2), row("c", 3)], 1))).toBe("a c2");
  expect(told(without([row("a"), row("b", 2)], 0))).toBe("b");
});
