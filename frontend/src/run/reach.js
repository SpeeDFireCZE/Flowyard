// SPDX-License-Identifier: AGPL-3.0-or-later
// Run to a step (plan 19, Task 3): whether a start leads to a step, and which start a run to it takes -
// the last run's start when it leads there (its data can be taken again), else the first that does.
export function reaches(definition, from, to) {
  const seen = new Set([from]);
  const frontier = [from];
  while (frontier.length) {
    const current = frontier.pop();
    for (const edge of definition.edges) {
      if (edge.from === current && !seen.has(edge.to)) {
        seen.add(edge.to);
        frontier.push(edge.to);
      }
    }
  }
  return seen.has(to);
}

// A step of a package is reached through a Run package that calls it, when the package's input leads to the step
// (the owner, 11. 12.: a run to the package's input said no start leads there; the server's packages.through): by
// connections turned on, and not through a call turned off, as the server goes (code review of 1.2.1).
export function leadsTo(definition, from, to, seen = new Set()) {
  const nodes = definition.nodes || [];
  const pack = nodes.find((node) => node.id === to)?.package;
  if (!pack) return reaches(definition, from, to);
  const live = { ...definition, edges: (definition.edges || []).filter((edge) => !edge.disabled) };
  const entry = nodes.find((node) => node.package === pack && node.type === "packageInput");
  if (!entry || seen.has(pack) || !reaches(live, entry.id, to)) return false;
  return nodes.some((node) => node.type === "runPackage" && node.params?.package === pack
    && node.settings?.disabled !== true && leadsTo(live, from, node.id, new Set([...seen, pack])));
}

function leadingTo(definition, triggers, step) {
  return triggers.filter((trigger) => leadsTo(definition, trigger.id, step));
}

export function startFor(definition, triggers, step, lastStart) {
  const leading = leadingTo(definition, triggers, step);
  return leading.find((trigger) => trigger.id === lastStart) || leading[0] || null;
}

// The starts a run to a step asks among (review of plan 19): several lead there and none is the last
// run's start (whose data it could take); empty when there is nothing to ask.
export function startChoices(definition, triggers, step, lastStart) {
  const leading = leadingTo(definition, triggers, step);
  return leading.length > 1 && !leading.some((trigger) => trigger.id === lastStart) ? leading : [];
}
