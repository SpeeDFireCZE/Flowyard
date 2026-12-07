// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { actionOf, choiceOf, savedProblem, stepChoices, workflowOptions } from "./failure.js";

const nodes = [
  { id: "m", name: "Start", type: "manualTrigger" },
  { id: "oops", name: "Oops", type: "errorTrigger" },
  { id: "t", name: "Tell", type: "set" },
  { id: "late", name: "Late", type: "errorTrigger" },
];

describe("the Action on failure of a start step (plan 17, Task 8)", () => {
  test("offers the steps On error of the flow, in its order", () => {
    expect(stepChoices(nodes)).toEqual([{ id: "oops", name: "Oops" }, { id: "late", name: "Late" }]);
    expect(stepChoices([])).toEqual([]);
  });

  test("reads the choice of a step's settings", () => {
    expect(choiceOf({})).toEqual({ run: "none", node: null, workflow: null });
    expect(choiceOf({ on_failure: { run: "step", node: "oops" } })).toEqual({ run: "step", node: "oops", workflow: null });
    expect(choiceOf({ on_failure: { run: "workflow", workflow: 7, set_by: 3 } }))
      .toEqual({ run: "workflow", node: null, workflow: 7 });
    expect(choiceOf({ on_failure: "nonsense" })).toEqual({ run: "none", node: null, workflow: null });
  });

  test("makes the setting of a choice, keeping who chose an unchanged workflow and never writing it", () => {
    const before = { run: "workflow", workflow: 7, set_by: 3 };
    expect(actionOf({ run: "none" }, before)).toBe(null);
    expect(actionOf({ run: "step", node: "oops" }, before)).toEqual({ run: "step", node: "oops" });
    expect(actionOf({ run: "workflow", workflow: 7 }, before)).toEqual(before);
    expect(actionOf({ run: "workflow", workflow: 9 }, before)).toEqual({ run: "workflow", workflow: 9 });
    expect(actionOf({ run: "workflow", workflow: 9 }, null)).toEqual({ run: "workflow", workflow: 9 });
  });

  test("names a chosen workflow by what the reader sees, not by what they may choose (review I-3)", () => {
    const list = [{ id: 2, name: "Handler" }];
    expect(workflowOptions(list, 2, "Hidden")).toEqual(list);
    expect(workflowOptions(list, 7, "Hidden")).toEqual([...list, { id: 7, name: "Hidden" }]);
    expect(workflowOptions(list, null, "Hidden")).toEqual(list);
    const seen = { workflow: 7, name: "Alerts", problem: "It has no step On error." };
    expect(workflowOptions(list, 7, "Hidden", seen)).toEqual([...list, { id: 7, name: "Alerts" }]);
    expect(workflowOptions(list, 7, "Hidden", { workflow: 7, name: null, problem: null }))
      .toEqual([...list, { id: 7, name: "Hidden" }]);
    expect(workflowOptions(list, 9, "Hidden", seen)).toEqual([...list, { id: 9, name: "Hidden" }]); // another one
  });

  test("says why the saved choice would not start, while it is still the choice", () => {
    const saved = { workflow: 7, name: "Alerts", problem: "It has no step On error." };
    expect(savedProblem({ run: "workflow", workflow: 7 }, saved)).toBe("It has no step On error.");
    expect(savedProblem({ run: "workflow", workflow: 8 }, saved)).toBe(null);
    expect(savedProblem({ run: "none" }, saved)).toBe(null);
    expect(savedProblem({ run: "workflow", workflow: 7 }, null)).toBe(null);
  });
});
