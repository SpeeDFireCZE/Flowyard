// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { startsFor } from "./reach.js";

const flow = { nodes: [{ id: "m", type: "manualTrigger" }, { id: "w", type: "webhookTrigger" }, { id: "a" }, { id: "b" }],
  edges: [{ from: "m", to: "a" }, { from: "a", to: "b" }, { from: "w", to: "b" }] };
const triggers = flow.nodes.filter((node) => node.type);
const starts = (...given) => startsFor(...given).map((one) => one.id);

test("a start leads to a step, and to itself, by connections turned on (plan 19; the audit of 24. 12.)", () => {
  expect(starts(flow, [triggers[1]], "b", null)).toEqual(["w"]);
  expect(starts(flow, [triggers[1]], "a", null)).toEqual([]);
  expect(starts(flow, triggers, "m", null)).toEqual(["m"]);
  const off = { ...flow, edges: flow.edges.map((one) => (one.from === "a" ? { ...one, disabled: true } : one)) };
  expect(starts(off, triggers, "b", null)).toEqual(["w"]);  // the server too says that m does not reach it
});

test("the last run's start alone when it leads there, else every one that does: of several one is chosen (review of plan 19)", () => {
  expect(starts(flow, triggers, "a", null)).toEqual(["m"]);
  expect(starts(flow, triggers, "b", "w")).toEqual(["w"]);
  expect(starts(flow, triggers, "b", "x")).toEqual(["m", "w"]);
  expect(starts({ ...flow, nodes: [...flow.nodes, { id: "z" }] }, triggers, "z", null)).toEqual([]);
});

describe("a step of a package (the owner, 11. 12.: a run to the package's input said no start leads there)", () => {
  const node = (id, type, more = {}) => ({ id, type, name: id, position: [0, 0], params: {}, ...more });
  const edge = (from, to) => ({ from, output: "main", to, input: "main" });
  const definition = {
    nodes: [node("start", "manualTrigger"), node("call", "runPackage", { params: { package: "p" } }),
      node("in", "packageInput", { package: "p" }), node("check", "httpRequest", { package: "p" }),
      node("loose", "noOp", { package: "p" }), node("out", "packageOutput", { package: "p" })],
    edges: [edge("start", "call"), edge("in", "check")],
  };
  const triggers = [definition.nodes[0]];

  test("is reached through a Run package that calls it", () => {
    expect(starts(definition, triggers, "in", null)).toEqual(["start"]);
    expect(starts(definition, triggers, "check", null)).toEqual(["start"]);
  });

  test("not a step its input does not lead to, nor one of a package nothing calls", () => {
    expect(starts(definition, triggers, "loose", null)).toEqual([]);
    const uncalled = { ...definition, edges: definition.edges.filter((one) => one.from !== "start") };
    expect(starts(uncalled, triggers, "check", null)).toEqual([]);
  });

  test("not through a Run package turned off: it calls nothing (code review of 1.2.1)", () => {
    const off = { ...definition, nodes: definition.nodes.map((one) => (one.id === "call"
      ? { ...one, settings: { disabled: true } } : one)) };
    expect(starts(off, triggers, "check", null)).toEqual([]);
  });

  test("not through a connection turned off, as the server (code review of 1.2.1)", () => {
    const cut = { ...definition, edges: definition.edges.map((one) => (one.from === "start"
      ? { ...one, disabled: true } : one)) };
    expect(starts(cut, triggers, "check", null)).toEqual([]);
    expect(starts(cut, triggers, "call", null)).toEqual([]);
  });
});
