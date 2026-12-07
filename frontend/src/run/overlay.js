// SPDX-License-Identifier: AGPL-3.0-or-later
// A run drawn on the canvas (design of runs, B7): each step as it ran (success, error, skipped) or
// never reached, with how many items came in and went out; each connection with how many items it
// carried (a turned-off one carries none). Keys of connections are those of the canvas (graph.js).
import { edgeKey } from "../graph.js";

function total(counts) {
  return Object.values(counts || {}).reduce((sum, count) => sum + count, 0);
}

export function fromRun(run) {
  const steps = Object.fromEntries((run.steps || []).map((step) => [step.node_id, step]));
  const nodes = {};
  for (const node of run.definition?.nodes || []) {
    const step = steps[node.id];
    nodes[node.id] = step ? { status: step.status, inputCount: step.input_count, outputCount: total(step.output_counts),
      reused: Boolean(step.reused), times: step.times ?? 1 }
      : { status: "unreached", inputCount: 0, outputCount: 0, reused: false, times: 0 };
  }
  const edges = {};
  for (const edge of run.definition?.edges || []) {
    const source = steps[edge.from];
    edges[edgeKey(edge)] = edge.disabled || !source ? 0 : (source.output_counts?.[edge.output] || 0);
  }
  return { nodes, edges };
}

// The steps whose data in the run no longer hold (plan 19): changed since it (type, parameters,
// settings) or the connections into them changed; a run to a step runs them again.
function into(definition) {
  const found = {};
  for (const edge of definition?.edges || []) {
    (found[edge.to] ||= []).push(`${edge.from}:${edge.output}:${edge.input}:${Boolean(edge.disabled)}`);
  }
  for (const list of Object.values(found)) list.sort();
  return found;
}
// The same JSON whatever the order of its keys (the server compares values, not texts).
function stable(value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stable(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value ?? null);
}

// A step as Run to this step compares it (runs/taken.py): all of it but its place on the canvas.
function withoutPlace(node) {
  const { position: _position, ...rest } = node || {};
  return stable(rest);
}

// The steps of the run whose data no longer hold: a step that changed (or the connections into it),
// and what the run walked after it (review of plan 19: its data came from the changed one).
export function changedSince(run, definition) {
  if (!run?.definition) return [];
  const old = Object.fromEntries(run.definition.nodes.map((node) => [node.id, node]));
  const ran = new Set((run.steps || []).map((step) => step.node_id));
  const before = into(run.definition);
  const now = into(definition);
  const changed = new Set(definition.nodes.filter((node) => ran.has(node.id) && (!old[node.id]
    || withoutPlace(old[node.id]) !== withoutPlace(node) || stable(before[node.id]) !== stable(now[node.id])))
    .map((node) => node.id));
  const frontier = [...changed];
  while (frontier.length) {
    const current = frontier.pop();
    for (const edge of definition.edges || []) {
      if (edge.from === current && ran.has(edge.to) && !changed.has(edge.to)) {
        changed.add(edge.to);
        frontier.push(edge.to);
      }
    }
  }
  return definition.nodes.filter((node) => changed.has(node.id)).map((node) => node.id);
}

// Each step's state in words too (a screen reader hears what the colours say); `t` translates.
export function stateText(status, count, t) {
  const words = { success: t("Done"), error: t("Failed"), skipped: t("Skipped"), unreached: t("Not reached"),
    changed: t("Changed since the run") };
  return status === "success" ? `${words.success}, ${t("Items: {count}", { count })}` : words[status] || status;
}

// The words of a layer: each step's state, and each connection's items ({count, label}; tn from
// texts.js, plan 16 Task 1).
export function labelled(layer, t, tn) {
  for (const node of Object.values(layer.nodes)) {
    node.text = stateText(node.status, node.outputCount, t) + (node.reused ? ` · ${t("Data from the last run")}` : "")
      + (node.times > 1 && tn ? ` · ${tn("{count} time", node.times)}` : ""); // the batches of a loop (plan 20)
  }
  if (tn) {
    layer.edges = Object.fromEntries(Object.entries(layer.edges).map(([key, count]) =>
      [key, { count, label: tn("{count} item", count) }]));
  }
  return layer;
}
