// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { durationText, goesOn, mayCancel, rowOf, stepThatFailed } from "./history.js";

const TYPES = { webhookTrigger: { label: "Webhook" }, emailTrigger: { label: "Email received" }, "acme.zone": { label: "Zone changed" } };

describe("a row of the list of runs", () => {
  it("names a run by its date and time, then how it ended, how it started, where and how long", () => {
    const row = rowOf({ id: 9, status: "error", trigger: "manualTrigger", triggered_by: { name: "Mia" },
                        environment: "production", duration_ms: 1500, queued_at: "2026-11-28T10:00:00+00:00",
                        started_at: "2026-11-28T17:12:05+00:00" }, TYPES, { language: "cs", timeZone: "Europe/Prague" });
    expect([row.title, row.kind, row.mark, row.state, row.started, row.environment, row.took])
      .toEqual(["Run 28. 11. 2026 18:12:05", "danger", "!", "Failed", "By hand, Mia", "Production", "1.5 s"]);
    expect(rowOf({ id: 3, status: "queued", trigger: "webhookTrigger", environment: "uat", duration_ms: null,
                   queued_at: "2026-11-28T10:00:00+00:00", started_at: null }, TYPES, { language: "en", timeZone: "UTC" }))
      .toMatchObject({ kind: "live", state: "Waits", started: "Webhook", environment: "UAT", place: "uat", took: "",
                       title: "Run 11/28/2026, 10:00:00 AM" });
    // a start by its step's own name, a custom one too; one the server no longer has by its type
    for (const [trigger, started] of [["emailTrigger", "Email received"], ["acme.zone", "Zone changed"], ["gone.step", "gone.step"]]) {
      expect(rowOf({ id: 4, status: "success", trigger, environment: "production", duration_ms: 20,
                     queued_at: "2026-11-28T10:00:00+00:00", started_at: null }, TYPES).started).toBe(started);
    }
  });

  it("writes a time as milliseconds, seconds or minutes and seconds", () => {
    expect([durationText(350), durationText(1500), durationText(125000), durationText(null)])
      .toEqual(["350 ms", "1.5 s", "2 min 5 s", ""]);
  });
});


describe("cancelling a run", () => {
  it("is for a runner and up, while the run waits or runs", () => {
    expect(["queued", "running", "success", "error", "canceled"].map((status) => mayCancel({ status }, true)))
      .toEqual([true, true, false, false, false]);
    expect(mayCancel({ status: "running" }, false)).toBe(false);
    expect([{ status: "queued" }, { status: "running" }, { status: "waiting" }, { status: "success" }, null].map(goesOn)).toEqual([true, true, false, false, false]);
    expect(mayCancel({ status: "running", cancel_requested: true }, true)).toBe(false); // asked already
  });
});

describe("the step that a run failed at", () => {
  const steps = [{ id: "m", type: "manualTrigger" }, { id: "c", type: "runPackage", params: { package: "P" } }, { id: "in", type: "httpRequest", package: "P" },
    { id: "other", type: "set", package: "P" }];

  it("is the one inside of a package, whose sentence the package fails with (review of plan 99)", () => {
    const run = { status: "error", error: "404", error_step: "c", steps: [{ node_id: "other", status: "error", error: { message: "gone on" } },
      { node_id: "in", status: "error", error: { message: "404" } }, { node_id: "c", status: "error", error: { message: "404" } }] };
    expect(stepThatFailed(run, steps).id).toBe("in");
    expect(stepThatFailed({ ...run, steps: run.steps.slice(2) }, steps).id).toBe("c"); // the package itself: none is chosen in it
  });

  it("is nobody's in a run that did not fail, or at a step that is gone", () => {
    expect(stepThatFailed({ status: "success", error_step: null, steps: [] }, steps)).toBe(null);
    expect(stepThatFailed({ status: "error", error_step: "gone", steps: [] }, steps)).toBe(null);
    expect(stepThatFailed(null, steps)).toBe(null);
    expect(stepThatFailed({ status: "error", error: "no", error_step: "m", steps: [] }, steps).id).toBe("m");
  });
});

it("a run's place is its environment's key, for its badge (the owner, 3. 12.: PROD and UAT were hard to tell)", () => {
  expect(rowOf({ id: 5, status: "success", trigger: "manualTrigger", environment: "production" }).place).toBe("production");
  expect(rowOf({ id: 6, status: "success", trigger: "manualTrigger", environment: "elsewhere" }).place).toBe("other");
});
