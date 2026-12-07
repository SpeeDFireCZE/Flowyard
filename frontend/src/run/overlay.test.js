// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it, test } from "vitest";
import { changedSince, fromRun, labelled } from "./overlay.js";

const definition = {
  nodes: [{ id: "m" }, { id: "i" }, { id: "t" }, { id: "f" }, { id: "x" }, { id: "never" }],
  edges: [
    { from: "m", output: "main", to: "i", input: "main" },
    { from: "i", output: "true", to: "t", input: "main" },
    { from: "i", output: "false", to: "f", input: "main" },
    { from: "t", output: "main", to: "x", input: "main", disabled: true },
  ],
};
const run = {
  definition,
  error_step: null,
  steps: [
    { node_id: "m", status: "success", input_count: 0, output_counts: { main: 1 } },
    { node_id: "i", status: "success", input_count: 1, output_counts: { true: 1, false: 0 } },
    { node_id: "t", status: "error", input_count: 1, output_counts: { main: 0 } },
    { node_id: "f", status: "skipped", input_count: 0, output_counts: { main: 0 } },
  ],
};

describe("the layer of a run on the canvas", () => {
  it("marks each step as it ran, and the steps it never reached", () => {
    const layer = fromRun(run);
    expect(layer.nodes.m).toEqual({ status: "success", inputCount: 0, outputCount: 1, reused: false, times: 1 });
    expect(layer.nodes.i.outputCount).toBe(1);
    expect(layer.nodes.t.status).toBe("error");
    expect(layer.nodes.f.status).toBe("skipped");
    expect(layer.nodes.never).toEqual({ status: "unreached", inputCount: 0, outputCount: 0, reused: false, times: 0 });
  });

  it("counts the items each connection carried; a turned-off one carries nothing", () => {
    const layer = fromRun(run);
    expect(layer.edges["m:main->i:main"]).toBe(1);
    expect(layer.edges["i:true->t:main"]).toBe(1);
    expect(layer.edges["i:false->f:main"]).toBe(0);
    expect(layer.edges["t:main->x:main"]).toBe(0);
  });
});

test("the connections of a run carry their items in words, and an idle one says 0", async () => {
  const { setTexts } = await import("../texts.js");
  setTexts({ "{count} item_one": "{count} položka", "{count} item_few": "{count} položky",
    "{count} item_other": "{count} položek" }, "cs");
  const { t, tn } = await import("../texts.js");
  const layer = labelled(fromRun(run), t, tn);
  expect(layer.edges["m:main->i:main"]).toEqual({ count: 1, label: "1 položka" });
  expect(layer.edges["i:false->f:main"]).toEqual({ count: 0, label: "0 položek" });
});

describe("data from the last run and steps changed since (plan 19, Task 3)", () => {
  const ran = { definition: { nodes: [{ id: "m", type: "manualTrigger", params: {} }, { id: "a", type: "set", params: { x: 1 } },
    { id: "b", type: "set", params: {} }], edges: [{ from: "m", output: "main", to: "a", input: "main" },
    { from: "a", output: "main", to: "b", input: "main" }] },
  steps: [{ node_id: "m", status: "success", reused: true, input_count: 0, output_counts: { main: 1 } },
    { node_id: "a", status: "success", reused: false, input_count: 1, output_counts: { main: 1 } }] };
  it("says how many batches of a loop a step ran (plan 20)", () => {
    const looped = { ...ran, steps: ran.steps.map((step) => (step.node_id === "a" ? { ...step, times: 3 } : step)) };
    const layer = labelled(fromRun(looped), (text, values) => text.replace("{count}", values?.count ?? ""),
      (text, count) => `${count} times`);
    expect(layer.nodes.a.times).toBe(3);
    expect(layer.nodes.a.text.endsWith(" · 3 times")).toBe(true);
    expect(layer.nodes.m.text.includes("times")).toBe(false);
  });
  it("marks a step whose data were taken from the last run", () => {
    expect(fromRun(ran).nodes.m.reused).toBe(true);
    expect(fromRun(ran).nodes.a.reused).toBe(false);
  });
  it("finds the steps that changed since the run, by their settings or the connections into them", () => {
    const now = JSON.parse(JSON.stringify(ran.definition));
    expect(changedSince(ran, now)).toEqual([]);
    now.nodes[1].params.x = 2;
    expect(changedSince(ran, now)).toEqual(["a"]);
    const rewired = JSON.parse(JSON.stringify(ran.definition));
    rewired.edges[0].disabled = true;
    expect(changedSince(ran, rewired)).toEqual(["a"]);
    expect(changedSince(null, now)).toEqual([]);
  });
  it("marks what the run walked after a changed step too, never a step that only moved or wrote its keys anew", () => {
    const all = { ...ran, steps: [...ran.steps, { node_id: "b", status: "success", reused: false, input_count: 1,
      output_counts: { main: 1 } }] };
    const now = JSON.parse(JSON.stringify(all.definition));
    now.nodes[1].params.x = 2;
    expect(changedSince(all, now)).toEqual(["a", "b"]);
    const same = JSON.parse(JSON.stringify(all.definition));
    same.nodes[1] = { params: { x: 1 }, type: "set", id: "a", position: [500, 500] };
    expect(changedSince(all, same)).toEqual([]);
    const renamed = JSON.parse(JSON.stringify(all.definition));
    renamed.nodes[0].name = "Begin";
    expect(changedSince(all, renamed)).toEqual(["m", "a", "b"]);
  });
});
