// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { seen } from "./seen.js";

test("what turns a text round or cannot be seen is written out", () => {
  expect(seen("CZ65 \u202e1234 5678\u202c")).toBe("CZ65 ‹U+202E›1234 5678‹U+202C›");
  expect(seen("am\u200bount\ufeff a\u200db")).toBe("am‹U+200B›ount‹U+FEFF› a‹U+200D›b");
});

test("a text of any script, an emoji of several parts, a number and markup stay as they are", () => {
  for (const text of ["Příliš žluťoučký", "\u{1f469}\u200d\u{1f4bb}", "می\u200cخواهم", "<b>x</b>\n\t", "עברית"]) expect(seen(text)).toBe(text);
  expect(seen(42)).toBe("42");
});
