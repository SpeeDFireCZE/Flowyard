// SPDX-License-Identifier: AGPL-3.0-or-later
import { language, t } from "../texts.js";

// The runs of a workflow in the editor's tab Runs (design of runs, B7; plan 16, Task 4): each named by
// the date and time it started (the owner asked for it, not its number), how it ended
// (a mark and a word), how it started (by whom, when by hand), where and how long it took.
const ENDS = { queued: "Waits", running: "Running", success: "Done", error: "Failed", canceled: "Stopped",
  waiting: "Waits for an answer" };

const KINDS = { success: "ok", error: "danger", canceled: "muted", queued: "live", running: "live", waiting: "live" };
export const MARKS = { ok: "✓", danger: "!", muted: "–", live: "…" };
export const PLACES = { production: "Production", uat: "UAT" };

export function durationText(milliseconds) {
  if (milliseconds === null || milliseconds === undefined) return "";
  if (milliseconds < 1000) return t("{ms} ms", { ms: milliseconds });
  const seconds = milliseconds / 1000;
  if (seconds < 60) return t("{seconds} s", { seconds: seconds.toFixed(1) });
  return t("{minutes} min {seconds} s", { minutes: Math.floor(seconds / 60), seconds: Math.floor(seconds % 60) });
}

// The date and time of a moment as the page's language writes them, to the second (two runs a minute
// apart stay apart); in the browser's time zone unless one is given (tests).
function momentText(stamp, { language: code = language(), timeZone } = {}) {
  const date = new Date(stamp);
  if (!stamp || Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(code, { day: "numeric", month: "numeric", year: "numeric", hour: "2-digit",
    minute: "2-digit", second: "2-digit", timeZone }).format(date);
}

// `types`: the steps by type, as the server names them (the start a run began with).
export function rowOf(run, types = {}, where = {}) {
  const kind = KINDS[run.status] || "muted";
  const started = run.trigger === "manualTrigger" ? t("By hand") : types[run.trigger]?.label ?? run.trigger;
  return {
    id: run.id, title: t("Run {when}", { when: momentText(run.started_at || run.queued_at, where) }), kind,
    mark: MARKS[kind],
    state: ENDS[run.status] ? t(ENDS[run.status]) : run.status,
    started: run.triggered_by ? `${started}, ${run.triggered_by.name}` : started,
    environment: PLACES[run.environment] ? t(PLACES[run.environment]) : run.environment,
    place: PLACES[run.environment] ? run.environment : "other", // its badge's colour (the owner, 3. 12.)
    took: durationText(run.duration_ms),
  };
}

// Whether the run holds a place, or waits for one; one that waits for an answer does neither.
export const goesOn = (run) => ["queued", "running"].includes(run?.status);

// How a run of the editor goes or ended, as a sentence (no number: the owner, 28. 11.; Open the run shows it).
export function runStatus(run) {
  if (run.status === "queued") return t("The run waits for a free place…");
  if (run.status === "running") return t("The run is running…");
  if (run.status === "success") return t("The run is done.");
  if (run.status === "canceled") return t("The run was stopped.");
  if (run.status === "waiting") return t("The run waits for an answer at {step}.", { step: run.approval?.step || "" });
  return t("The run failed: {error}", { error: run.error || "" });
}

// The step of `steps` that a run failed at, null when it did not or the step is gone: a package fails with the sentence of
// one of its steps, and that one is meant (review of plan 99).
export function stepThatFailed(run, steps) {
  if (run?.status !== "error") return null;
  const step = steps.find((one) => one.id === run.error_step) || null;
  if (step?.type !== "runPackage") return step;
  const inside = steps.filter((one) => one.package === step.params?.package);
  const failed = run.steps.filter((record) => record.status === "error" && record.error?.message === run.error);
  return inside.find((one) => failed.some((record) => record.node_id === one.id)) || step;
}

// Whether the run's line offers Stop the run (review of plan 16, I2): a runner and up, while the run waits or
// runs and nobody has asked to stop it yet.
export function mayCancel(run, mayRun) {
  return Boolean(mayRun && ["queued", "running", "waiting"].includes(run.status) && !run.cancel_requested);
}
