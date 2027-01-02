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

// What outputs hold, whichever run has their files: each has copies of its own, under other ids.
function contentOf(outputs) {
  const fileOf = ([name, file]) => [name, file?.name, file?.mime, file?.size];
  const contentOfItem = (item) => [item.json, Object.entries(item.binary || {}).map(fileOf)];
  return JSON.stringify(Object.values(outputs).map((items) => items.map(contentOfItem)));
}

// Pinned outputs with the files as the record of a run has them; null when it has other data.
function withFilesOf(record, outputs) {
  const taken = Object.fromEntries(Object.entries(outputs).map(([name, items]) =>
    [name, (record?.outputs?.[name] || []).slice(0, items.length)]));
  return contentOf(taken) === contentOf(outputs) ? copyOf(taken) : null;
}

// The pins after a run that took them: those with files take the run's own copies of them, for the run they came from may
// go (a newer debug run replaces it; review of plan 30, I4). Nothing else of a pin changes: a package that is called twice
// has the data of its steps twice, and other data may have been pinned while the run waited (second review of plan 99).
export function renewed(pins, records) {
  return Object.fromEntries(Object.entries(pins).map(([id, outputs]) => {
    const hasFiles = filesOf({ [id]: outputs }).size > 0;
    return [id, (hasFiles && withFilesOf(records[id], outputs)) || outputs];
  }));
}
