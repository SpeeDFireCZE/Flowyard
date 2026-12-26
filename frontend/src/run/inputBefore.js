// SPDX-License-Identifier: AGPL-3.0-or-later
// A step's input before it runs (spec 2026-11-29-flowyard-debug-runs-design.md; plan 26, Task 5): what the steps
// before it gave in the editor's last run, joined as the engine joins them (engine/walk.py): each input of the
// step apart (a Merge's a and b), the connections into it in the order of the definition's connections, one
// turned off left out, and a loop's way back (it comes after the loop's first batch; review I2). A step before it
// without data there (no record, or one that failed) is `missing`; `empty`: nothing came, and nothing is missing.

import { reached } from "../graph.js";

export const GAVE = ["success", "skipped"]; // how a step ended whose data the steps after it take
const BACK = "back"; // a loop's way back (engine/loops.py BACK)

// `records`: {id of a step before it: its record in the run with its data (outputs, output_counts), or null}.
export function inputBefore(definition, nodeId, inputs, records) {
  const found = new Map(inputs.filter((name) => name !== BACK).map((name) => [name, { input: name, items: [], count: 0 }]));
  const missing = [];
  for (const edge of definition.edges || []) {
    if (edge.to !== nodeId || edge.disabled || edge.input === BACK) continue;
    const record = records[edge.from];
    if (!record || !GAVE.includes(record.status)) {
      if (!missing.includes(edge.from)) missing.push(edge.from);
      continue;
    }
    if (!found.has(edge.input)) found.set(edge.input, { input: edge.input, items: [], count: 0 });
    const into = found.get(edge.input);
    into.items.push(...((record.outputs || {})[edge.output] || []));
    into.count += (record.output_counts || {})[edge.output] || 0;
  }
  const shown = [...found.values()];
  return { inputs: shown, missing, empty: !missing.length && shown.every((one) => !one.count && !one.items.length) };
}

// The steps whose data a step may read before it runs (plan 74; the owner, 9. 12.: a field of the first step on the
// third): those on its ways in by the connections now, a turned-off one and a loop's way back left out (the steps of
// its batch come after the loop). With the workflow's `nodes`, a step of a package reads also what came before a Run
// package that calls it, as the engine gives it (the owner, 11. 12.: a webhook's value); not that call: it has not
// ended, and not one turned off: it calls nothing.
export function stepsLeadingTo(edges, nodeId, nodes = []) {
  // a turned-off connection brings nothing (review of plans 74-75, M7), a loop's way back comes after
  const ways = edges.filter((edge) => !edge.disabled && edge.input !== BACK);
  const packages = new Map(nodes.map((node) => [node.id, node.package]));
  const found = new Set();
  const entered = new Set();
  const starts = [nodeId];
  for (const start of starts) {  // and the calls of the packages met on the way
    for (const id of reached([start], ways, true)) {
      if (id !== start) found.add(id);
      const pack = packages.get(id);
      if (!pack || entered.has(pack)) continue;
      entered.add(pack);
      starts.push(...nodes.filter((node) => node.type === "runPackage" && node.params?.package === pack
        && node.settings?.disabled !== true).map((node) => node.id));
    }
  }
  found.delete(nodeId);
  return [...found];
}

// The choices of Data of (plans 18, 74): the steps of a run `wanted`, once each (a step of a loop's body has a record a
// batch; review of plans 74-75, M7), in the run's order, named as now.
export function earlierChoices(steps, wanted, names) {
  const seen = new Set();
  return [...steps].sort((a, b) => a.position - b.position)
    .filter((one) => wanted(one) && !seen.has(one.node_id) && seen.add(one.node_id))
    .map((one) => ({ id: one.node_id, name: names[one.node_id] || one.node_name }));
}

// What an expression reads under the name of a step, of its record in a run (engine/items.py by_name): a loop gives its
// Done, any other step the items of all its outputs.
export function readByName(record) {
  const read = (by) => (record.node_type === "loop" ? [by.done] : Object.values(by));
  const sum = (by) => read(by).reduce((all, one) => all + (one || 0), 0);
  return { items: read(record.outputs).flatMap((items) => items || []), count: sum(record.output_counts),
    shown: sum(record.outputs_shown) };
}

// A pinned step's record, as a run of the editor would take it (the owner, 11. 12. 2026: a pin overrides the step's
// output until it is unpinned): the steps after it see the pin, not what it gave in the last run.
export function pinnedRecord(outputs) {
  return { status: "success", outputs,
    output_counts: Object.fromEntries(Object.entries(outputs).map(([name, items]) => [name, items.length])) };
}
