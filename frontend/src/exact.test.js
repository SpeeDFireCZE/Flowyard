// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { LongNumber, changesIn, copyOf, parseExact } from "./exact.js";
import { createGraph, moveAll, setParams, undo } from "./graph.js";
import { schemaOf, tableOf } from "./run/schema.js";
import { pinOf, typedPin } from "./run/pinning.js";
import { fromField, toField } from "./settings/fields.js";

const ID = "90071992547409931";  // 90071992547409940 to JavaScript

test("a whole number of any length is read and written as it stands; every other value as ever", () => {
  const text = `{"id":${ID},"minus":-${ID},"list":[9007199254740993,1],"text":"${ID}","real":0.1,"big":1e+21,"year":2026}`;
  expect(JSON.stringify(parseExact(text))).toBe(text);
  expect(parseExact(text)).toMatchObject({ year: 2026, real: 0.1, text: ID });
  expect(parseExact(text).id).toBeInstanceOf(LongNumber);
  expect(JSON.stringify(copyOf(parseExact(text)))).toBe(text);
  expect([copyOf(undefined), parseExact("9007199254740991")]).toEqual([null, 9007199254740991]);
});

test("it stays through the editor: a typed body, Undo, a pin, the data shown", () => {
  const param = { name: "body", kind: "json" };
  const { value } = fromField(param, `{"id": ${ID}}`, null);
  expect(toField(param, value)).toBe(`{\n  "id": ${ID}\n}`);
  const graph = createGraph({ nodes: [{ id: "a", name: "A", type: "httpRequest", position: [0, 0], params: {} }], edges: [] });
  setParams(graph, "a", { body: value });
  moveAll(graph, { a: [50, 0] });
  undo(graph);
  expect(JSON.stringify(graph.definition.nodes[0].params)).toBe(`{"body":{"id":${ID}}}`);
  expect(JSON.stringify(typedPin(`[{"id": ${ID}}]`, ["main"]).outputs)).toBe(`{"main":[{"json":{"id":${ID}}}]}`);
  const record = parseExact(`{"status":"success","outputs":{"main":[{"json":{"id":${ID}}}]},"output_counts":{"main":1}}`);
  expect(JSON.stringify(pinOf(record))).toBe(`{"main":[{"json":{"id":${ID}}}]}`);
  expect(schemaOf(record.outputs.main)[0]).toMatchObject({ path: "id", type: "number", sample: ID });
  expect(tableOf(record.outputs.main).rows).toEqual([["1", ID]]);
});

test("a browser that would change it is told apart, a number in quotes or a real one never", () => {
  expect(changesIn(`{"id": ${ID}}`, false)).toBe(true);
  for (const text of [`{"id": "${ID}"}`, '{"a": 1234567890123456}', '{"a": 1.2345678901234567890}', `{"say": "\\"${ID}"}`]) {
    expect(changesIn(text, false)).toBe(false);
  }
  expect(changesIn(`{"id": ${ID}}`, true)).toBe(false);
});
