// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 65: the names a field of the input offers, from the items the Input panel shows.
import { expect, test } from "vitest";
import { addName, fieldNames } from "./inputFields.js";
import { offeredItems } from "./offered.js";

const ITEMS = [
  { json: { customer: { email: "a@example.com", address: { city: { name: { first: "x", deeper: 1 } } } }, total: 1,
    tags: ["a"], lines: [{ sku: "1" }] }, binary: { invoice: {} } },
  { json: { total: 2, note: "only here", "odd.name": 3 }, binary: { photo: {} } },
];

test("every field once, sorted, with a dot for depth, never through a list", () => {  // RF 1, 2
  expect(fieldNames(ITEMS, "field")).toEqual(["customer", "customer.address", "customer.address.city",
    "customer.address.city.name", "customer.email", "lines", "note", "odd.name", "tags", "total"]);
});

test("a list's fields, and the item's files", () => {
  expect(fieldNames(ITEMS, "list")).toEqual(["lines", "tags"]);
  expect(fieldNames(ITEMS, "file")).toEqual(["invoice", "photo"]);
  expect(fieldNames([], "field")).toEqual([]);
});

test("a name added once after a comma", () => {  // RF 3
  expect(addName("", "total")).toBe("total");
  expect(addName("total", "note")).toBe("total, note");
  expect(addName("total, note", "total")).toBe("total, note");
  expect(addName("total,  ", "note")).toBe("total, note");
});

test("several names: what follows the last comma narrows", () => {  // RF 3
  const param = { suggestions: ["note", "total", "tags"].map((value) => ({ value, label: value })) };
  expect(offeredItems(param, "total, ta", true, true).items.map((one) => one.value)).toEqual(["tags"]);
  expect(offeredItems(param, "total, ", true, true).items.map((one) => one.value)).toEqual(["note", "tags"]);
});
