// SPDX-License-Identifier: AGPL-3.0-or-later
// Pinned data (plan 30; the owner, 3. 12.): the editor's only: a step's output from a run of the editor, or typed by
// hand (plan 53), given instead of running the step in the editor's next runs; kept with the workflow on the server
// (api.pins), so a reload keeps them.
import { changesIn, copyOf, parseExact } from "../exact.js";
import { LONG_NUMBER } from "../settings/fields.js";

// The outputs of a step's record to pin, or null: a step that did not succeed, or whose data the run kept cut.
export function pinOf(record) {
  if (!record || record.status !== "success" || !record.outputs) return null;
  const counts = record.output_counts || {};
  const cut = Object.entries(record.outputs).some(([name, items]) => (counts[name] ?? items.length) > items.length);
  return cut ? null : copyOf(record.outputs);
}

// Data typed by hand (plan 53): JSON, a list of objects or one object, as the items of the step's first output.
// {outputs} or {problem} (a translation key).
export function typedPin(text, outputs) {
  if (!outputs.length) return { problem: "This step has no output to pin." };
  if (changesIn(text)) return { problem: LONG_NUMBER };
  let value;
  try {
    value = parseExact(text);
  } catch {
    return { problem: "Write JSON: a list of objects, or one object." };
  }
  const list = Array.isArray(value) ? value : [value];
  if (!list.length || !list.every((one) => one !== null && typeof one === "object" && !Array.isArray(one))) {
    return { problem: "Write JSON: a list of objects, or one object." };
  }
  return { outputs: { [outputs[0]]: list.map((one) => ({ json: one })) } };
}

// The ids of the files the pinned outputs carry: each lies in the run it was taken from, not in the last one.
export function filesOf(pins) {
  const items = Object.values(pins).flatMap((outputs) => Object.values(outputs).flat());
  return new Set(items.flatMap((item) => Object.values(item.binary || {}).map((file) => file?.id)));
}

// A run's request with the pins of the steps still in its content (none: the request as it was).
export function withPins(request, pins) {
  const here = new Set(request.definition.nodes.map((node) => node.id));
  const kept = Object.fromEntries(Object.entries(pins).filter(([id]) => here.has(id)));
  return Object.keys(kept).length ? { ...request, pinned: kept } : request;
}

// The steps whose pinned data differ between two sets of pins (renewed: kept on the server again; review of
// plans 51-54, I1).
export function changedPins(before, after) {
  return Object.keys(after).filter((id) => JSON.stringify(before[id]) !== JSON.stringify(after[id]));
}

// The pins after a run that took them: each from that run's record of its step, which holds the run's own copies
// of the files (the run they came from may go: a newer debug run replaces it; review of plan 30, I4). A pin whose
// record is missing or cut stays as it was.
export function renewed(pins, records) {
  return Object.fromEntries(Object.entries(pins).map(([id, outputs]) => [id, pinOf(records[id]) || outputs]));
}
