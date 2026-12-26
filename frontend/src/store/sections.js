// SPDX-License-Identifier: AGPL-3.0-or-later
// The store's sections (plan 69; the owner, 8. 12.): the server says each step's section, its label and its order
// (flowyard/nodes/sections.py); here what the store draws from them (plan 72: the four groups gathered under Flowyard),
// the search and the sections a person opened.
// Without a search every section shows, folded unless opened; with one, only the sections with a match, open, with
// only the matching steps.
import { PACKAGE_ENDS } from "../graph.js";

// Flowyard's own steps: the four groups, gathered in one section under their headings (plan 72; the owner, 8. 12.)
const FLOWYARD = new Set(["trigger", "action", "logic", "data"]);

export function isTrigger(type) {
  return type.group === "trigger";
}

// The steps of the store by their section, in the server's order; a package's two ends come with New package.
function partsOf(types) {
  const parts = new Map();
  for (const type of types) {
    if (PACKAGE_ENDS.includes(type.type)) continue;
    const { section: key, section_order: order, section_label: label } = type;
    if (!parts.has(key)) parts.set(key, { key, order, label, steps: [] });
    parts.get(key).steps.push(type);
  }
  return [...parts.values()].sort((one, other) => one.order - other.order);
}

function matches(type, wanted) {
  return !wanted || type.label.toLowerCase().includes(wanted)
    || String(type.description ?? "").toLowerCase().includes(wanted);
}

// [{key, label, family, parts: [{key, label, steps}], steps, open, caption}] in the server's order. `family`:
// flowyard, service or custom; `caption`: the first service (the store says "Services" before it); `open`: the keys
// of the sections opened by hand.
// `folded`: the sections folded by hand during this search (review of plans 69-73: a heading did nothing visible while
// searching); a new search opens them all again.
export function storeSections(types, query, open, folded = new Set()) {
  const wanted = String(query ?? "").trim().toLowerCase();
  const parts = partsOf(types)
    .map(({ key, label, steps }) => ({ key, label, steps: steps.filter((type) => matches(type, wanted)) }))
    .filter((part) => part.steps.length);
  const ours = parts.filter((part) => FLOWYARD.has(part.key));
  const sections = parts.filter((part) => !FLOWYARD.has(part.key)).map((part) => ({
    key: part.key, label: part.label, family: part.key === "custom" ? "custom" : "service", parts: [part] }));
  if (ours.length) sections.unshift({ key: "flowyard", label: "Flowyard", family: "flowyard", parts: ours });
  const found = sections.map((section) => ({ ...section, steps: section.parts.flatMap((part) => part.steps),
    open: wanted ? !folded.has(section.key) : open.has(section.key) }));
  const firstService = found.find((section) => section.family === "service");
  if (firstService) firstService.caption = true;
  return found;
}
