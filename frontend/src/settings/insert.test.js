// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { asJson, inText } from "./insert.js";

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
