// SPDX-License-Identifier: AGPL-3.0-or-later
// What an answer of Save means to the editor (design of the editor, E4): saved (with warnings), a
// newer version saved meanwhile (E6), problems by step, or a failure.
export function interpret(status, body) {
  if (status === 200) return { ok: true, version: body.version, warnings: body.warnings || [] };
  if (status === 409) return { conflict: { newer: body.newer, savedBy: body.saved_by, savedAt: body.saved_at } };
  if (status === 422 && Array.isArray(body.problems)) return { problems: body.problems };
  return { failed: true };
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
