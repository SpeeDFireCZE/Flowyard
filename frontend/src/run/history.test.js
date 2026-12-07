// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { durationText, mayCancel, rowOf } from "./history.js";

const t = (key, values = {}) => Object.entries(values).reduce((text, [name, value]) => text.replace(`{${name}}`, value),
  key.split("#")[0]);

describe("a row of the list of runs", () => {
  it("names a run by its date and time, then how it ended, how it started, where and how long", () => {
    const row = rowOf({ id: 9, status: "error", trigger: "manualTrigger", triggered_by: { name: "Mia" },
                        environment: "production", duration_ms: 1500, queued_at: "2026-11-28T10:00:00+00:00",
                        started_at: "2026-11-28T17:12:05+00:00" }, t, { language: "cs", timeZone: "Europe/Prague" });
    expect([row.title, row.kind, row.mark, row.state, row.started, row.environment, row.took])
      .toEqual(["Run 28. 11. 2026 18:12:05", "danger", "!", "Failed", "By hand, Mia", "Production", "1.5 s"]);
    expect(rowOf({ id: 3, status: "queued", trigger: "webhookTrigger", environment: "uat", duration_ms: null,
                   queued_at: "2026-11-28T10:00:00+00:00", started_at: null }, t, { language: "en", timeZone: "UTC" }))
      .toMatchObject({ kind: "live", state: "Waits", started: "Webhook", environment: "UAT", place: "uat", took: "",
                       title: "Run 11/28/2026, 10:00:00 AM" });
    expect(rowOf({ id: 4, status: "success", trigger: "emailTrigger", environment: "production", duration_ms: 20,
                   queued_at: "2026-11-28T10:00:00+00:00", started_at: null }, t).started).toBe("Email received");
  });

  it("writes a time as milliseconds, seconds or minutes and seconds", () => {
    expect([durationText(350, t), durationText(1500, t), durationText(125000, t), durationText(null, t)])
      .toEqual(["350 ms", "1.5 s", "2 min 5 s", ""]);
  });
});


describe("cancelling a run", () => {
  it("is for a runner and up, while the run waits or runs", () => {
    expect(["queued", "running", "success", "error", "canceled"].map((status) => mayCancel({ status }, true)))
      .toEqual([true, true, false, false, false]);
    expect(mayCancel({ status: "running" }, false)).toBe(false);
    expect(mayCancel({ status: "running", cancel_requested: true }, true)).toBe(false); // asked already
  });
});

it("a run's place is its environment's key, for its badge (the owner, 3. 12.: PROD and UAT were hard to tell)", () => {
  const t = (key) => key;
  expect(rowOf({ id: 5, status: "success", trigger: "manualTrigger", environment: "production" }, t).place).toBe("production");
  expect(rowOf({ id: 6, status: "success", trigger: "manualTrigger", environment: "elsewhere" }, t).place).toBe("other");
});
