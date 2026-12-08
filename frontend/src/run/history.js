// SPDX-License-Identifier: AGPL-3.0-or-later
import { language } from "../texts.js";

// The runs of a workflow in the editor's tab Runs (design of runs, B7; plan 16, Task 4): each named by
// the date and time it started (the owner asked for it, not its number), how it ended
// (a mark and a word), how it started (by whom, when by hand), where and how long it took.
const STARTS = { manualTrigger: "By hand", webhookTrigger: "Webhook", scheduleTrigger: "Schedule", errorTrigger: "On error",
  emailTrigger: "Email received", formTrigger: "Form start", jiraTrigger: "Jira: event" };
const ENDS = { queued: "Waits", running: "Running", success: "Done", error: "Failed", canceled: "Stopped",
  waiting: "Waits for an answer" };

const KINDS = { success: "ok", error: "danger", canceled: "muted", queued: "live", running: "live", waiting: "live" };
const MARKS = { ok: "✓", danger: "!", muted: "–", live: "…" };
const PLACES = { uat: "UAT", production: "Production" };

export function durationText(milliseconds, t) {
  if (milliseconds === null || milliseconds === undefined) return "";
  if (milliseconds < 1000) return t("{ms} ms", { ms: milliseconds });
  const seconds = milliseconds / 1000;
  if (seconds < 60) return t("{seconds} s", { seconds: seconds.toFixed(1) });
  return t("{minutes} min {seconds} s", { minutes: Math.floor(seconds / 60), seconds: Math.floor(seconds % 60) });
}

// The date and time of a moment as the page's language writes them, to the second (two runs a minute
// apart stay apart); in the browser's time zone unless one is given (tests).
export function momentText(stamp, { language: code = language(), timeZone } = {}) {
  const date = new Date(stamp);
  if (!stamp || Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(code, { day: "numeric", month: "numeric", year: "numeric", hour: "2-digit",
    minute: "2-digit", second: "2-digit", timeZone }).format(date);
}

export function rowOf(run, t, where = {}) {
  const kind = KINDS[run.status] || "muted";
  const started = STARTS[run.trigger] ? t(STARTS[run.trigger]) : run.trigger;
  return {
    id: run.id, title: t("Run {when}", { when: momentText(run.started_at || run.queued_at, where) }), kind,
    mark: MARKS[kind],
    state: ENDS[run.status] ? t(ENDS[run.status]) : run.status,
    started: run.triggered_by ? `${started}, ${run.triggered_by.name}` : started,
    environment: PLACES[run.environment] ? t(PLACES[run.environment]) : run.environment,
    place: PLACES[run.environment] ? run.environment : "other", // its badge's colour (the owner, 3. 12.)
    took: durationText(run.duration_ms, t),
  };
}

// Whether the run's line offers Cancel (review of plan 16, I2): a runner and up, while the run waits or
// runs and nobody has asked to stop it yet.
export function mayCancel(run, mayRun) {
  return Boolean(mayRun && ["queued", "running", "waiting"].includes(run.status) && !run.cancel_requested);
}
