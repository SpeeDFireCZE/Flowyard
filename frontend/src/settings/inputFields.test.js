// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 65: the names a field of the input offers, from the items the Input panel shows.
import { expect, test } from "vitest";
import { addName, fieldNames, partsOf } from "./inputFields.js";
import CASES from "./names.cases.json";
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

test("a list of names is read and written as the steps read it: one with a comma in quotes (plan 95)", () => {
  for (const [text, names] of CASES.read) expect([...new Set(partsOf(text).map((one) => one.name).filter(Boolean))], text).toEqual(names);
  for (const [names, text] of CASES.write) expect(names.reduce((sum, one) => addName(sum, one), ""), text).toBe(text);
  expect(addName('id, "Cena, Kč"', "Cena, Kč")).toBe('id, "Cena, Kč"');
  expect(addName('"Cena, Kč"', "id")).toBe('"Cena, Kč", id');
});

test("a comma of an expression in such a list is its own (review of plan 95)", () => {
  const list = '{{ json.tags | join(", ") }}';
  expect(addName(list, "id")).toBe(`${list}, id`);
  expect(addName("id", list)).toBe(`id, ${list}`);
  expect(partsOf(`a, x{{ f(1, 2) }}y, `).map((one) => one.name)).toEqual(["a", "x{{ f(1, 2) }}y", ""]);
  expect(partsOf("{{ json.a, b").map((one) => one.name)).toEqual(["{{ json.a", "b"]); // while it is being written
});

test("a name with a comma that is there is not offered again, and what follows it narrows", () => {
  const param = { suggestions: ["Cena, Kč", "id", "Cena bez DPH"].map((value) => ({ value, label: value })) };
  const offered = (typed) => offeredItems(param, typed, true, true).items.map((one) => one.value);
  expect(offered('"Cena, Kč", ')).toEqual(["id", "Cena bez DPH"]);
  expect(offered('id, "Cena, Kč", cen')).toEqual(["Cena bez DPH"]);
  expect(partsOf('id, "Cena, Kč", cen').at(-1)).toEqual({ at: 15, name: "cen" });
});

test("a field under one without a name is not offered: no step could be told it", () => {
  expect(fieldNames([{ json: { "": { n: 1 }, " ": 2, a: { "": 3, b: 4 } } }], "field")).toEqual(["a", "a.b"]);
});

test("several names: what follows the last comma narrows", () => {  // RF 3
  const param = { suggestions: ["note", "total", "tags"].map((value) => ({ value, label: value })) };
  expect(offeredItems(param, "total, ta", true, true).items.map((one) => one.value)).toEqual(["tags"]);
  expect(offeredItems(param, "total, ", true, true).items.map((one) => one.value)).toEqual(["note", "tags"]);
});
