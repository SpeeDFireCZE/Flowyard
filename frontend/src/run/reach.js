// SPDX-License-Identifier: AGPL-3.0-or-later
// Run to a step (plan 19, Task 3): whether a start leads to a step, by connections turned on (as the server's
// walk.members_of), and which starts a run to it may begin with.
import { reached } from "../graph.js";

const reaches = (definition, from, to) => reached([from], definition.edges.filter((edge) => !edge.disabled)).has(to);

// A step of a package is reached through a Run package that calls it, when the package's input leads to the step
// (the owner, 11. 12.: a run to the package's input said no start leads there; the server's packages.through), and not
// through a call turned off (code review of 1.2.1).
function leadsTo(definition, from, to) {
  const pack = definition.nodes.find((node) => node.id === to)?.package;
  if (!pack) return reaches(definition, from, to);
  const entry = definition.nodes.find((node) => node.package === pack && node.type === "packageInput");
  return Boolean(entry) && reaches(definition, entry.id, to) && definition.nodes.some((node) => node.type === "runPackage"
    && node.params?.package === pack && node.settings?.disabled !== true && reaches(definition, from, node.id));
}

// The last run's start when it leads to the step (its data can be taken again), else all that do: of several the person
// chooses (review of plan 19).
export function startsFor(definition, triggers, step, lastStart) {
  const leading = triggers.filter((trigger) => leadsTo(definition, trigger.id, step));
  const last = leading.find((trigger) => trigger.id === lastStart);
  return last ? [last] : leading;
}
