// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { asCode, asJson, expressionAround, inText } from "./insert.js";

test("a place in a JSON being written is in a text or outside of one, escaped quotes and all", () => {
  const json = '{"a\\"b": "x", "c": ';
  expect([0, 1, 2, 5, 6, 7, 10, 11, 12, 13, json.length].map((at) => inText(json, at)))
    .toEqual([false, false, true, true, true, false, true, true, false, false, false]);
});

test("an expression of an earlier step goes in as JSON takes it", () => {
  const expression = '{{ steps["It\'s \\"Pay\\""][0]["unit price"] }}';
  for (const [json, at] of [['{"order": ""}', 11], ['{"order": }', 10], ['{"order": "no. ', 15]]) {
    const whole = `${json.slice(0, at)}${asJson(expression, json, at)}${json.slice(at)}`;
    const closed = at === 15 ? `${whole}"}` : whole;
    expect(JSON.parse(closed).order).toBe(at === 15 ? `no. ${expression}` : expression);
  }
});

test("into the Code step an expression goes as JavaScript reads it: {{ json.id }} was a block of its own there", () => {
  const written = (expression) => ["all", "each"].map((mode) => asCode(expression, mode));
  expect(written('{{ json.order["unit price"] }}')).toEqual(['items[0].order["unit price"]', 'item.order["unit price"]']);
  expect(written('{{ json["2nd"] }}')).toEqual(['items[0]["2nd"]', 'item["2nd"]']);
  expect(written("{{ binary.invoice.name }}")).toEqual(["files[0].invoice.name", "files.invoice.name"]);
  expect(written('{{ steps["It\'s"][0].id }}')).toEqual(['steps["It\'s"][0].id', 'steps["It\'s"][0].id']);
  expect(written("{{ json.answer | trim }}")).toEqual(["items[0].answer?.trim()", "item.answer?.trim()"]);
  // a program has no origin
  expect(written('{{ origin["Say \\"$1\\" ]"].lines[0].sku }}')).toEqual(Array(2).fill('steps["Say \\"$1\\" ]"][0].lines[0].sku'));
});

test("a place within an expression that is there takes a part of it", () => {
  const text = "a {{ json.b }} c {{ json.";
  expect([0, 2, 3, 4, 9, 12, 13, 14, 16, 18, 19, text.length].map((at) => expressionAround(text, at) !== null))
    .toEqual([false, false, false, true, true, true, false, false, false, false, true, true]);
  expect(expressionAround(text, 5, 9)).toEqual({ from: 2, to: 14, isEmpty: false });
  expect([expressionAround("", 0), expressionAround(text, 5, 16)]).toEqual([null, null]);
  expect(["a {{ }} b", "a {{}} b", "a {{ "].map((one) => expressionAround(one, 4))).toEqual([{ from: 2, to: 7, isEmpty: true }, { from: 2, to: 6, isEmpty: true }, { from: 2, to: 5, isEmpty: true }]);
});
