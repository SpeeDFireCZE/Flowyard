// SPDX-License-Identifier: AGPL-3.0-or-later
// The Action on failure of a start step (spec 2026-11-28-flowyard-action-on-failure-design.md; plan 17,
// Task 8): settings.on_failure runs a step On error of the flow ({run: "step", node}) or another
// workflow ({run: "workflow", workflow, set_by}). Who chose a workflow (set_by) is the server's to
// say: the editor keeps the one it had for an unchanged workflow and never writes one.
const NONE = { run: "none", node: null, workflow: null };

// The steps On error of the flow, in its order: what a start step may run.
export function stepChoices(nodes) {
  return (nodes || []).filter((node) => node.type === "errorTrigger").map((node) => ({ id: node.id, name: node.name }));
}

// The choice the step's settings hold: {run: "none" | "step" | "workflow", node, workflow}.
export function choiceOf(settings) {
  const action = settings?.on_failure;
  if (action?.run === "step") return { ...NONE, run: "step", node: action.node };
  if (action?.run === "workflow") return { ...NONE, run: "workflow", workflow: action.workflow };
  return { ...NONE };
}

// The setting of a choice (null: none); `before` is the setting it had.
export function actionOf(choice, before) {
  if (choice.run === "step") return { run: "step", node: choice.node };
  if (choice.run !== "workflow") return null;
  if (before?.run === "workflow" && before.workflow === choice.workflow) return { ...before };
  return { run: "workflow", workflow: choice.workflow };
}

// The workflows to offer: those the editor may choose, and the chosen one when it is not among them
// (chosen by somebody else; the server keeps it on a save that leaves it as it is): by its name when
// the reader sees it (`saved`: what the API says of the step's saved choice), else named `hidden`
// (review of plan 17, I-3: one may see a workflow and not choose it).
export function workflowOptions(list, chosen, hidden, saved = null) {
  if (chosen === null || chosen === undefined || list.some((row) => row.id === chosen)) return list;
  const name = saved && saved.workflow === chosen && saved.name ? saved.name : hidden;
  return [...list, { id: chosen, name }];
}

// Why the step's saved choice would not start now, while the window still shows that choice.
export function savedProblem(choice, saved) {
  return choice.run === "workflow" && saved && saved.workflow === choice.workflow ? saved.problem || null : null;
}
