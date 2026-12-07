// SPDX-License-Identifier: AGPL-3.0-or-later
// Steps that miss something (plan 57; the owner, 6. 12.): the server's check of the content as it is built
// (POST /api/v1/workflows/{id}/check) by step; here what the step's label says and the next one the bar shows.

// What a step misses, in its own words: a field's or a credential's label, each once; a problem of no field (or
// of one the step does not show) by its field's name or its sentence.
export function missingLabels(problems, type) {
  const labels = new Map([...(type?.params || []), ...(type?.credentials || [])].map((one) => [one.name, one.label]));
  const said = [];
  for (const problem of problems || []) {
    const label = problem.field ? labels.get(problem.field) || problem.field : problem.message;
    if (label && !said.includes(label)) said.push(label);
  }
  return said;
}

// The unfinished steps in the content's order (a step gone meanwhile left out).
export function unfinishedOrder(nodes, steps) {
  return (nodes || []).map((node) => node.id).filter((id) => (steps[id] || []).length);
}

// The one after `current` (the first again after the last, or when `current` is none of them).
export function nextUnfinished(ids, current) {
  if (!ids.length) return null;
  const at = ids.indexOf(current);
  return ids[(at + 1) % ids.length];
}
