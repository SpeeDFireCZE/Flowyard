// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { GLOBALS, nameMarks, offsetOf } from "./codeMarks.js";

const names = (code, mode = "all") => nameMarks(code, mode).map((mark) => [mark.kind, mark.name, mark.line, mark.column]);

describe("the Code step's names marked as they are written (plan 81)", () => {
  test("a name nobody declared is marked where it stands, as VS Code does", () => {
    expect(names("const total = items.length;\nreturn [{ total: totl }];")).toEqual([["unknown", "totl", 2, 18]]);
  });

  test("declared names, parameters, the mode's names and the engine's globals are known", () => {
    const code = [
      "const { a, b: [c] } = items[0] || {};",
      "let d = 1; var e; function f(g, ...h) { return g + h.length + arguments.length; }",
      "const k = (m, { n } = {}) => m + n;",
      "for (const [p, q] of Object.entries(vars)) { console.log(p, q); }",
      "try { JSON.parse(env); } catch (err) { throw new Error(err.message); }",
      "class Thing { run() { return this; } }",
      "return items.map((one) => ({ ...one, a, c, d, e, f, k, steps, files, x: Math.max(1, 2), y: btoa('z') }));",
    ].join("\n");
    expect(names(code)).toEqual([]);
    expect(names("return { ...item, index };", "each")).toEqual([]);
    expect(names("return item;", "all")).toEqual([["unknown", "item", 1, 8]]);
  });

  test("keys, properties, labels, texts and comments are no names to know", () => {
    const code = "// totl here\nconst o = { unknownKey: 1, 'q': 2 };\nouter: for (const x of [1]) { break outer; }\n"
      + "return [{ text: `${o.unknownProp} totl`, s: 'totl', [o.q]: o.q }];";
    expect(names(code)).toEqual([]);
  });

  test("n8n's names are marked as n8n's (the owner's $(domain).isExecuted)", () => {
    expect(names("const done = $(domain).isExecuted;\nreturn $input.all();")).toEqual([
      ["n8n", "$", 1, 14], ["unknown", "domain", 1, 16], ["n8n", "$input", 2, 8]]);
  });

  test("code that does not parse marks no names (the server says where the syntax fails)", () => {
    expect(names("return items.map(x => (x;")).toEqual([]);
  });

  test("a line and a column (from 1) become the caret's place", () => {
    const text = "ab\ncde\nf";
    expect(offsetOf(text, 2, 2)).toBe(4);
    expect(offsetOf(text, 3, 1)).toBe(7);
    expect(offsetOf(text, 9, 9)).toBe(text.length);
    expect(offsetOf('"😀"; let let', 1, 10)).toBe(10);  // the server counts an emoji once
  });

  test("the engine's globals are QuickJS's own (tests/test_code_check.py compares them)", () => {
    expect(GLOBALS.includes("JSON") && GLOBALS.includes("btoa") && !GLOBALS.includes("window")).toBe(true);
  });
});
