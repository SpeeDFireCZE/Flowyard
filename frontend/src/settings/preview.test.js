// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { previewed } from "./preview.js";

test("the parameters whose value has an expression, as the text to preview (plan 18, Task 9)", () => {
  const params = [{ name: "url", kind: "text" }, { name: "n", kind: "number" }, { name: "body", kind: "json" },
    { name: "rows", kind: "pairs" }, { name: "plain", kind: "text" }];
  const values = { url: "https://x/{{ json.id }}", n: "{{ json.n }}", body: { a: "{{ json.a }}" },
    rows: [{ name: "a", value: "{{ json.a }}" }], plain: "no expression" };
  expect(previewed(params, values)).toEqual([["url", "https://x/{{ json.id }}"], ["n", "{{ json.n }}"],
    ["body", '{"a":"{{ json.a }}"}']]);
  expect(previewed(params, {})).toEqual([]);
});
