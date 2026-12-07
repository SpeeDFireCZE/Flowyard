// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { hasExpression, parts } from "./expressions.js";

test("a text splits into plain parts and {{ }} parts (the owner, 4. 12.: expressions marked in the fields)", () => {
  expect(parts("https://{{ vars.base }}/orders/{{ json.id }}")).toEqual([
    { text: "https://", expr: false }, { text: "{{ vars.base }}", expr: true }, { text: "/orders/", expr: false },
    { text: "{{ json.id }}", expr: true }]);
  expect(parts("plain")).toEqual([{ text: "plain", expr: false }]);
  expect(parts("")).toEqual([]);
});

test("an expression not closed yet is marked to its end; one over lines too", () => {
  expect(parts("a {{ json.")).toEqual([{ text: "a ", expr: false }, { text: "{{ json.", expr: true }]);
  expect(parts("{{ items\n | length }} x")).toEqual([{ text: "{{ items\n | length }}", expr: true },
    { text: " x", expr: false }]);
});

test("only a text with {{ is marked", () => {
  expect(hasExpression("a {{ b }}")).toBe(true);
  expect(hasExpression("a { b }")).toBe(false);
  expect(hasExpression(null)).toBe(false);
});
