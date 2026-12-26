// SPDX-License-Identifier: AGPL-3.0-or-later
// What the editor may ask of a browser: a pattern or a function it does not know stops a whole file, and the editor with it.
// Safari of iOS 15 is the oldest one (the last for an iPhone 7 or an iPad Air 2); each name with the Safari that has it.
import { expect, test } from "vitest";

const NEWER = { "(?<!": 16.4, "(?<=": 16.4, "AbortSignal.timeout": 16, "AbortSignal.any": 17.4, ".toSorted(": 16, ".toReversed(": 16,
  ".toSpliced(": 16, "Object.groupBy": 17.4, "Map.groupBy": 17.4, "Promise.withResolvers": 17.4, "Array.fromAsync": 16.4 };
const sources = import.meta.glob(["./**/*.js", "./**/*.vue", "!./**/*.test.js"], { query: "?raw", import: "default", eager: true });

test("the editor asks for nothing newer than its oldest browser has", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(80);
  const asked = Object.entries(sources).flatMap(([name, text]) => {
    const code = text.replace(/(^|\s)\/\/.*$/gm, "");  // a comment may name them
    return Object.keys(NEWER).filter((one) => code.includes(one)).map((one) => `${name}: ${one}`);
  });
  expect(asked).toEqual([]);
});
