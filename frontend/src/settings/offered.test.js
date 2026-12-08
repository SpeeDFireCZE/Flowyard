// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 64: a field offers values in a list under it, anything else may still be typed.
import { expect, test } from "vitest";
import { SHOWN, offeredItems, shownValue, typedValue } from "./offered.js";

const item = (value, label = String(value)) => ({ value, label });
const SEPARATOR = { kind: "text", suggestions: [item(",", "Comma (,)"), item(";", "Semicolon (;)"), item("\t", "Tab"),
  item("|", "Vertical bar (|)")] };
const ZONES = { kind: "text", suggestions: ["UTC", "Africa/Abidjan", "Europe/Paris", "Europe/Prague",
  ...Array.from({ length: 80 }, (_, n) => `Etc/Zone${n}`)].map((zone) => item(zone)) };
const CODES = { kind: "number", suggestions: [item(200, "200 OK"), item(404, "404 Not Found")] };

test("all of them, from the start, until something is typed", () => {
  expect(offeredItems(SEPARATOR, ";", false).items.map((one) => one.value)).toEqual([",", ";", "\t", "|"]);
});

test("typed text narrows them by value or label, in any case; never more than SHOWN drawn", () => {  // RF 5
  expect(offeredItems(ZONES, "prag", true).items.map((one) => one.value)).toEqual(["Europe/Prague"]);
  expect(offeredItems(SEPARATOR, "semi", true).items.map((one) => one.value)).toEqual([";"]);
  const all = offeredItems(ZONES, "", false);
  expect([all.items.length, all.more]).toEqual([SHOWN, ZONES.suggestions.length - SHOWN]);
  expect(SHOWN).toBe(50);
});

test("a tab is shown by its name, and its name typed is a tab; another character stays itself", () => {  // RF 3
  expect(shownValue(SEPARATOR, "\t")).toBe("Tab");
  expect(shownValue(SEPARATOR, ";")).toBe(";");
  expect(typedValue(SEPARATOR, "tab")).toBe("\t");
  expect(typedValue(SEPARATOR, "Tab")).toBe("\t");
  expect(typedValue(SEPARATOR, ";")).toBe(";");
  expect(typedValue(SEPARATOR, "#")).toBe("#");
});

test("an expression typed stays as typed", () => {  // RF 1
  expect(typedValue(ZONES, "{{ json.zone }}")).toBe("{{ json.zone }}");
  expect(offeredItems(ZONES, "{{ json.zone }}", true).items).toEqual([]);
});

test("a number's offered values stay numbers, its label found by the number typed", () => {  // RF 4
  expect(offeredItems(CODES, "", false).items[1]).toEqual(item(404, "404 Not Found"));
  expect(offeredItems(CODES, "40", true).items.map((one) => one.value)).toEqual([404]);
  expect(shownValue(CODES, 404)).toBe("404");
});
