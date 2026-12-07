// SPDX-License-Identifier: AGPL-3.0-or-later
// A step's input before it runs (spec 2026-11-29-flowyard-debug-runs-design.md; plan 26, Task 5): what the steps
// before it gave in the editor's last run, joined as the engine joins them (engine/walk.py): each input of the
// step apart (a Merge's a and b), the connections into it in the order of the definition's connections, one
// turned off left out, and a loop's way back (it comes after the loop's first batch; review I2). A step before it
// without data there (no record, or one that failed) is `missing`; `empty`: nothing came, and nothing is missing.

const GAVE = ["success", "skipped"];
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
