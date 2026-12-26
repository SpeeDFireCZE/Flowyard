// SPDX-License-Identifier: AGPL-3.0-or-later
// What an answer of Save means to the editor (design of the editor, E4): saved (with warnings), a
// newer version saved meanwhile (E6), problems by step, or a refusal - and in what words.
import { parseExact } from "./exact.js";
import { t } from "./texts.js";

export function interpret(status, body) {
  if (status === 200) {
    return { ok: true, version: body.version, warnings: body.warnings, uatOn: body.uat_on, productionOn: body.production_on };
  }
  if (status === 409) return { conflict: { newer: body.newer, savedBy: body.saved_by, savedAt: body.saved_at } };
  if (status === 422 && Array.isArray(body.problems)) {
    // credentials the saver may not use: the person is asked, and it is saved without them (plan 87)
    return body.error === "credentials" ? { credentials: body.problems } : { problems: body.problems };
  }
  return {};
}

// Why a call was refused, said so that the person knows what to do: "Try again" helped in none of these (audit of
// 24. 12. 2026). `status` 0: no answer came.
export function whyRefused(status, body) {
  if (status === 0) return t("No answer came from the server.");
  if (status === 401) return t("You are signed out. Sign in in another window: this page keeps your work meanwhile.");
  if (status === 404) return t("It is no longer there: it was deleted, or it is in the trash.");
  if (status === 413) return t("It is too big: 2 MB at most.");
  return body?.message || (body?.problems || []).map((problem) => problem.message).join(" ")
    || t("Something went wrong. Try again later.");
}

// {steps: {step id: [{field, message}]}, workflow: [messages of the whole workflow]}
export function byStep(problems) {
  const steps = {};
  const workflow = [];
  for (const problem of problems) {
    if (problem.node_id) {
      (steps[problem.node_id] ||= []).push({ field: problem.field, message: problem.message,
        ...(problem.line ? { line: problem.line, column: problem.column || 0 } : {}) });  // Code's place (plan 81)
    } else {
      workflow.push(problem.message);
    }
  }
  return { steps, workflow };
}

const same = (one) => (other) => one.field === other.field && one.message === other.message;
const asIs = (node) => JSON.stringify({ ...node, position: null });

// What a save said of the content it sent (`content`, its text): by step, as long as the step stays as it was sent.
export function saidOf(problems, content) {
  return { ...byStep(problems), content, sent: new Map(parseExact(content).nodes.map((node) => [node.id, asIs(node)])) };
}
export const NOTHING_SAID = saidOf([], '{"nodes": []}');

// `said` without what the check of the same content says too: that goes with the next check, once it is mended (a step
// under its filled field went on saying "Fill this in"; audit of 24. 12. 2026).
export function onlyTheSaves(said, checked) {
  const steps = Object.fromEntries(Object.entries(said.steps).map(([id, all]) =>
    [id, all.filter((one) => !(checked.steps[id] || []).some(same(one)))]));
  return { ...said, steps };
}

// The problems of the step `node`: what the last save said, while it holds, and what the checks of the content say; each
// once.
export function problemsOf(node, said, ...checks) {
  const all = [...(said.sent.get(node.id) === asIs(node) ? said.steps[node.id] || [] : []),
    ...checks.flatMap((check) => check.steps[node.id] || [])];
  return all.filter((one, at) => all.findIndex(same(one)) === at);
}
