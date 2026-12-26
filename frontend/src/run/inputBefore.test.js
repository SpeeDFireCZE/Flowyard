// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { earlierChoices, inputBefore, pinnedRecord, readByName, stepsLeadingTo } from "./inputBefore.js";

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

// Plan 74 (the owner, 9. 12.): the steps whose data a step not run yet may read, by the connections now.
describe("the steps leading to a step", () => {
  const edge = (from, to, more = {}) => ({ from, output: "main", to, input: "main", ...more });

  test("those before it on its ways in, not another branch", () => {
    const edges = [edge("a", "b"), edge("b", "c"), edge("x", "y"), edge("a", "z")];
    expect(stepsLeadingTo(edges, "c").sort()).toEqual(["a", "b"]);
    expect(stepsLeadingTo(edges, "a")).toEqual([]);
  });

  test("a loop's way back makes no step of its batch lead to it; a turned-off connection does not count", () => {
    // turned off (review of plans 74-75, M7): what comes that way never reaches the step, as inputBefore leaves it out
    const edges = [edge("t", "l"), edge("l", "s", { output: "batch" }), edge("s", "l", { input: "back" }),
      edge("l", "d", { output: "done" }), edge("d", "e", { disabled: true }), edge("t", "e")];
    expect(stepsLeadingTo(edges, "s").sort()).toEqual(["l", "t"]);
    expect(stepsLeadingTo(edges, "e")).toEqual(["t"]);
  });

  test("in a package, also those before a Run package that calls it (the owner, 11. 12.: a webhook's value)", () => {
    const step = (id, type, more = {}) => ({ id, type, params: {}, ...more });
    const nodes = [step("hook", "webhookTrigger"), step("other", "set"),
      step("call", "runPackage", { params: { package: "p" } }),
      step("in", "packageInput", { package: "p" }), step("use", "set", { package: "p" }),
      step("callq", "runPackage", { package: "p", params: { package: "q" } }),
      step("inq", "packageInput", { package: "q" }), step("deep", "set", { package: "q" }),
      step("off", "runPackage", { params: { package: "p" }, settings: { disabled: true } })];
    const edges = [edge("hook", "call"), edge("in", "use"), edge("use", "callq"), edge("inq", "deep"),
      edge("other", "off")];
    // not the call itself (it has not ended), nor what leads to a call turned off
    expect(stepsLeadingTo(edges, "use", nodes).sort()).toEqual(["hook", "in"]);
    expect(stepsLeadingTo(edges, "deep", nodes).sort()).toEqual(["hook", "in", "inq", "use"]);
    expect(stepsLeadingTo(edges, "use").sort()).toEqual(["in"]);  // without the steps: by the connections only
  });
});

// The choices of Data of (plans 18, 74): once each, a step of a loop's body having a record a batch (review M7).
describe("the choices of Data of", () => {
  test("those wanted, once each, in the run's order, named as now", () => {
    const steps = [{ node_id: "b", node_name: "B", position: 3, status: "success" },
      { node_id: "a", node_name: "A", position: 0, status: "success" },
      { node_id: "b", node_name: "B", position: 5, status: "success" },
      { node_id: "c", node_name: "C", position: 4, status: "error" }];
    expect(earlierChoices(steps, (one) => one.status === "success", { a: "First" })).toEqual([
      { id: "a", name: "First" }, { id: "b", name: "B" }]);
  });
});

// A step pinned gives its pin to the steps after it, as a run of the editor would (the owner, 11. 12.: a pin overrides
// the step's output until it is unpinned).
describe("a pinned step before", () => {
  test("its pin is its record: the next step's input before it runs", () => {
    const pin = { main: [item("pinned")] };
    const found = inputBefore(definition([into("p", "n")]), "n", ["main"], { p: pinnedRecord(pin) });
    expect(found.inputs[0].items).toEqual([item("pinned")]);
    expect(pinnedRecord(pin).output_counts).toEqual({ main: 1 });
  });
});

test("under a step's name an expression reads all its outputs, under a loop's only its Done", () => {
  const record = (node_type, outputs, counts) => ({ node_type, outputs, output_counts: counts,
    outputs_shown: Object.fromEntries(Object.entries(outputs).map(([name, items]) => [name, items.length])) });
  expect(readByName(record("if", { true: [item(1)], false: [item(2), item(3)] }, { true: 1, false: 40 })))
    .toEqual({ items: [item(1), item(2), item(3)], count: 41, shown: 3 });
  // the batch too was offered: its field went in as an expression that gave something else
  expect(readByName(record("loop", { batch: [item(1)], done: [item(9)] }, { batch: 1, done: 1 })))
    .toEqual({ items: [item(9)], count: 1, shown: 1 });
  expect(readByName(record("loop", { batch: [item(1)] }, { batch: 1 }))).toEqual({ items: [], count: 0, shown: 0 });
});
