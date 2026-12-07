// SPDX-License-Identifier: AGPL-3.0-or-later
// A run waiting for an approval in the editor (plan 35; spec 2026-12-04-flowyard-approval-design.md, 4): the step it
// waits at and whether the viewer may answer in place (the API's run.approval), and the value of Approval's people.

export function waitingOf(run) {
  if (!run || run.status !== "waiting" || !run.approval) return null;
  return { step: run.approval.step, mayAnswer: Boolean(run.approval.may_answer), commentOn: Boolean(run.approval.comment_on) };
}

const PERSON = /^(user|group)-[1-9][0-9]*$/;

export function peopleValue(chosen) {
  const kept = [];
  for (const one of chosen || []) {
    if (typeof one === "string" && PERSON.test(one) && !kept.includes(one)) kept.push(one);
  }
  return kept;
}
