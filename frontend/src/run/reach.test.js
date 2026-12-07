// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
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
