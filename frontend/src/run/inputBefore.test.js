// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { inputBefore } from "./inputBefore.js";

const rec = (outputs, status = "success") => ({
  status, outputs, output_counts: Object.fromEntries(Object.entries(outputs).map(([name, items]) => [name, items.length])),
});
const item = (x) => ({ json: { x } });
const definition = (edges) => ({ nodes: [], edges });
const into = (from, to, output = "main", input = "main", disabled = false) => ({ from, output, to, input, ...(disabled ? { disabled } : {}) });

describe("a step's input before it runs (plan 26, Task 5)", () => {
  test("is what the step before gave along the connection", () => {
    const found = inputBefore(definition([into("a", "b")]), "b", ["main"], { a: rec({ main: [item(1), item(2)] }) });
    expect(found).toEqual({ inputs: [{ input: "main", items: [item(1), item(2)], count: 2 }], missing: [], empty: false });
  });

  test("joins two connections into one input in the order of the connections, as the engine", () => {
    const found = inputBefore(definition([into("c", "b"), into("a", "b")]), "b", ["main"],
      { a: rec({ main: [item("a")] }), c: rec({ main: [item("c")] }) });
    expect(found.inputs[0].items).toEqual([item("c"), item("a")]);
  });

  test("keeps a Merge's inputs apart, an IF's branch by its output", () => {
    const found = inputBefore(definition([into("i", "j", "true", "a"), into("f", "j", "main", "b")]), "j", ["a", "b"],
      { i: rec({ true: [item("yes")], false: [item("no")] }), f: rec({ main: [item("f")] }) });
    expect(found.inputs).toEqual([{ input: "a", items: [item("yes")], count: 1 }, { input: "b", items: [item("f")], count: 1 }]);
  });

  test("leaves a connection turned off out, and says which steps before have no data (Review Focus 4)", () => {
    const found = inputBefore(definition([into("a", "b"), into("c", "b", "main", "main", true), into("d", "b")]), "b",
      ["main"], { a: rec({ main: [item(1)] }), d: null, c: null });
    expect(found).toEqual({ inputs: [{ input: "main", items: [item(1)], count: 1 }], missing: ["d"], empty: false });
    expect(inputBefore(definition([into("a", "b")]), "b", ["main"], { a: rec({ main: [] }, "error") }).missing).toEqual(["a"]);
    expect(inputBefore(definition([into("a", "b")]), "b", ["main"], { a: rec({ main: [] }, "skipped") }).missing).toEqual([]);
  });

  test("counts what a step gave beyond what the run kept", () => {
    const cut = { status: "success", outputs: { main: [item(1)] }, output_counts: { main: 40 } };
    expect(inputBefore(definition([into("a", "b")]), "b", ["main"], { a: cut }).inputs[0]).toEqual(
      { input: "main", items: [item(1)], count: 40 });
  });
});

describe("the review of plan 26", () => {
  test("a loop's way back is no input before it runs (I2)", () => {
    const found = inputBefore(definition([into("a", "l"), into("b", "l", "main", "back")]), "l", ["main", "back"],
      { a: rec({ main: [item(1)] }), b: null });
    expect(found).toEqual({ inputs: [{ input: "main", items: [item(1)], count: 1 }], missing: [], empty: false });
  });

  test("says when the steps before gave nothing here (M3)", () => {
    const found = inputBefore(definition([into("i", "b", "false")]), "b", ["main"], { i: rec({ true: [item(1)], false: [] }) });
    expect(found.empty).toBe(true);
    expect(inputBefore(definition([]), "b", ["main"], {}).empty).toBe(true); // nothing comes into it
  });
});
