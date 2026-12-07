// SPDX-License-Identifier: AGPL-3.0-or-later
// The pure parts of the step window (plan 16, Task 3): which tab of its middle opens, and the line of
// its output - how the step ended and how many items it gave.
const SETTINGS_FIELDS = new Set(["on_error", "retry", "settings"]);

// "settings" when the problems of the last save are all in On error and Retry, else "parameters"
// (always "parameters" for a step without the tab Settings, a trigger).
export function openingTab(problems, hasSettings = true) {
  if (!hasSettings) return "parameters";
  const fields = (problems || []).map((problem) => problem.field).filter(Boolean);
  if (fields.length && fields.every((field) => SETTINGS_FIELDS.has(field))) return "settings";
  return "parameters";
}

const WORDS = { success: "Done", error: "Failed", skipped: "Skipped", unreached: "Not reached" };
const KINDS = { success: "ok", error: "danger" };

// {kind (ok, danger, muted), text} of a step of a run (null: never reached).
export function outputLine(step, t, tn) {
  const status = step ? step.status : "unreached";
  const word = t(WORDS[status] || status);
  if (status !== "success") return { kind: KINDS[status] || "muted", text: word };
  const count = Object.values(step.output_counts || {}).reduce((sum, value) => sum + value, 0);
  return { kind: "ok", text: `${word} · ${tn("{count} item", count)}` };
}
