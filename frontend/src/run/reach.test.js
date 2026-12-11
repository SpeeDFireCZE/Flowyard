// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { reaches, startChoices, startFor } from "./reach.js";

const flow = { nodes: [{ id: "m", type: "manualTrigger" }, { id: "w", type: "webhookTrigger" }, { id: "a" }, { id: "b" }],
  edges: [{ from: "m", to: "a" }, { from: "a", to: "b" }, { from: "w", to: "b" }] };
const triggers = flow.nodes.filter((node) => node.type);

test("whether a start leads to a step (plan 19, Task 3)", () => {
  expect(reaches(flow, "m", "b")).toBe(true);
  expect(reaches(flow, "w", "a")).toBe(false);
  expect(reaches(flow, "m", "m")).toBe(true);
});

test("the start of a run to a step: the last run's when it leads there, else the first that does", () => {
  expect(startFor(flow, triggers, "a", null)?.id).toBe("m");
  expect(startFor(flow, triggers, "b", "w")?.id).toBe("w");
  expect(startFor(flow, triggers, "b", "x")?.id).toBe("m");
  expect(startFor({ ...flow, nodes: [...flow.nodes, { id: "z" }] }, triggers, "z", null)).toBe(null);
});

test("the starts to ask among: several lead there and the last run's start is none of them (review of plan 19)", () => {
  expect(startChoices(flow, triggers, "b", null).map((one) => one.id)).toEqual(["m", "w"]);
  expect(startChoices(flow, triggers, "b", "w")).toEqual([]);
  expect(startChoices(flow, triggers, "a", null)).toEqual([]);
});

describe("a step of a package (the owner, 11. 12.: a run to the package's input said no start leads there)", () => {
  const node = (id, type, more = {}) => ({ id, type, name: id, position: [0, 0], params: {}, ...more });
  const edge = (from, to) => ({ from, output: "main", to, input: "main" });
  const definition = {
    nodes: [node("start", "manualTrigger"), node("call", "runPackage", { params: { package: "p" } }),
      node("in", "packageInput", { package: "p" }), node("check", "httpRequest", { package: "p" }),
      node("loose", "noOp", { package: "p" }), node("out", "packageOutput", { package: "p" }),
      node("inner", "packageInput", { package: "q" }), node("deep", "noOp", { package: "q" }),
      node("callq", "runPackage", { package: "p", params: { package: "q" } })],
    edges: [edge("start", "call"), edge("in", "check"), edge("check", "callq"), edge("inner", "deep")],
  };
  const triggers = [definition.nodes[0]];

  test("is reached through a Run package that calls it, also through a package in a package", () => {
    expect(startFor(definition, triggers, "in", null)?.id).toBe("start");
    expect(startFor(definition, triggers, "check", null)?.id).toBe("start");
    expect(startFor(definition, triggers, "deep", null)?.id).toBe("start");
  });

  test("not a step its input does not lead to, nor one of a package nothing calls", () => {
    expect(startFor(definition, triggers, "loose", null)).toBe(null);
    const uncalled = { ...definition, edges: definition.edges.filter((one) => one.from !== "start") };
    expect(startFor(uncalled, triggers, "check", null)).toBe(null);
  });

  test("not through a Run package turned off: it calls nothing (code review of 1.2.1)", () => {
    const off = { ...definition, nodes: definition.nodes.map((one) => (one.id === "call"
      ? { ...one, settings: { disabled: true } } : one)) };
    expect(startFor(off, triggers, "check", null)).toBe(null);
  });

  test("not through a connection turned off, as the server (code review of 1.2.1)", () => {
    const cut = { ...definition, edges: definition.edges.map((one) => (one.from === "start"
      ? { ...one, disabled: true } : one)) };
    expect(startFor(cut, triggers, "check", null)).toBe(null);
    expect(startFor(cut, triggers, "call", null)?.id).toBe("start");  // a step of no package: as before
  });
});
