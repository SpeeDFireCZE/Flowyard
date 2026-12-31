// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { seen } from "./seen.js";

test("what turns a text round or cannot be seen is written out", () => {
  expect(seen("CZ65 \u202e1234 5678\u202c")).toBe("CZ65 ‹U+202E›1234 5678‹U+202C›");
  expect(seen("am\u200bount\ufeff a\u200db")).toBe("am‹U+200B›ount‹U+FEFF› a‹U+200D›b");
});

test("the end of a line that a text ends with is seen: a command's or a file's equals nothing that was typed, and nobody saw why", () => {
  expect(seen("neexistuje\n")).toBe("neexistuje↵");
  expect(seen("a\nb\r\n\n")).toBe("a\nb↵↵"); // the lines within stay lines
  expect(seen("\n")).toBe("↵");
  expect(seen("\u202ea\n")).toBe("‹U+202E›a↵");
  expect(seen("x".repeat(9) + "\n".repeat(200_000) + "y")).toHaveLength(200_010); // in the time of its length
});

test("a text of any script, an emoji of several parts, a number and markup stay as they are", () => {
  for (const text of ["Příliš žluťoučký", "\u{1f469}\u200d\u{1f4bb}", "می\u200cخواهم", "<b>x</b>\n\t", "עברית"]) expect(seen(text)).toBe(text);
  expect(seen(42)).toBe("42");
});
