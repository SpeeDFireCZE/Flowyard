// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's texts (review of plan 09, M7): a value is put in as it is, $ signs too.
import { expect, test } from "vitest";
import { t } from "./texts.js";

test("a value with $ stays itself", () => {
  expect(t("{name} saved version {number} meanwhile ({when}).", { name: "$&", number: 2, when: "now" }))
    .toBe("$& saved version 2 meanwhile (now).");
  expect(t("{name} saved version {number} meanwhile ({when}).", { name: "a$1b$$", number: 3, when: "$`" }))
    .toBe("a$1b$$ saved version 3 meanwhile ($`).");
});

test("a text with a count takes the form of its number in the page's language", async () => {
  const { setTexts, tn } = await import("./texts.js");
  setTexts({ "{count} item_one": "{count} položka", "{count} item_few": "{count} položky",
    "{count} item_other": "{count} položek" }, "cs");
  expect([1, 2, 4, 5, 0, 21].map((count) => tn("{count} item", count)))
    .toEqual(["1 položka", "2 položky", "4 položky", "5 položek", "0 položek", "21 položek"]);
  setTexts({}, "en");
  expect([tn("{count} item", 1), tn("{count} item", 3)]).toEqual(["1 item", "3 item"]); // no table: the key
});


test("a translated text with a count keeps a # of its own", async () => {
  const { setTexts, tn } = await import("./texts.js");
  setTexts({ "{count} item_other": "{count} položek #2" }, "cs");
  expect(tn("{count} item", 7)).toBe("7 položek #2");
});

test("a value stands in a text as it is, also one that looks like a place in it (review of plan 92)", async () => {
  const { setTexts } = await import("./texts.js");
  setTexts({}, "en");
  expect(t("“{left}” {comparison} “{right}”", { left: "{right}{comparison}", right: "$& {left}", comparison: "equals" })).toBe("“{right}{comparison}” equals “$& {left}”");
  expect(t("{a} and {b}", { a: 1 })).toBe("1 and {b}");
});
