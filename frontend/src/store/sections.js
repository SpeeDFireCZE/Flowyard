// SPDX-License-Identifier: AGPL-3.0-or-later
// The store's sections (plan 69; the owner, 8. 12.): the server says each step's section, its label and its order
// (flowyard/nodes/sections.py); here what the store draws from them (plan 72: the four groups gathered under Flowyard),
// the search and the sections a person opened.
// Without a search every section shows, folded unless opened; with one, only the sections with a match, open, with
// only the matching steps. A step that does not say its section's order (an older server) goes to its group's.
import { t } from "../texts.js";
import { PACKAGE_ENDS } from "../graph.js";

// The order and the label of a group's section, when no step of the server describes it.
const GROUPS = { trigger: [0, "Triggers"], action: [1, "Actions"], logic: [2, "Logic"], data: [3, "Data"] };
// Flowyard's own steps: the four groups, gathered in one section under their headings (plan 72; the owner, 8. 12.)
const FLOWYARD = new Set(Object.keys(GROUPS));

export function isTrigger(type) {
  return type.group === "trigger";
}

function saysItsSection(type) {
  return Number.isInteger(type.section_order);
}

// Where a step is listed: the section it says, or else its group's, as the server describes it for another step or,
// when no step says it, as the editor knows it.
function placeOf(type, described) {
  if (saysItsSection(type)) return { key: type.section, order: type.section_order, label: type.section_label };
  const group = described.get(type.group);
  const [order, title] = GROUPS[type.group] ?? [99, type.group];
  return { key: type.group, order: group?.order ?? order, label: group?.label ?? t(title) };
}

// The steps of the store by their section, in the server's order; a package's two ends come with New package.
function partsOf(types) {
  const described = new Map(types.filter(saysItsSection)
    .map((type) => [type.section, { order: type.section_order, label: type.section_label }]));
  const parts = new Map();
  for (const type of types) {
    if (PACKAGE_ENDS.includes(type.type)) continue;
    const place = placeOf(type, described);
    if (!parts.has(place.key)) parts.set(place.key, { ...place, steps: [] });
    parts.get(place.key).steps.push(type);
  }
  return [...parts.values()].sort((one, other) => one.order - other.order);
}

function matches(type, wanted) {
  return !wanted || type.label.toLowerCase().includes(wanted)
    || String(type.description ?? "").toLowerCase().includes(wanted);
}

// [{key, label, family, parts: [{key, label, steps}], steps, count, open, caption}] in the server's order. `family`:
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
  const found = sections.map((section) => {
    const steps = section.parts.flatMap((part) => part.steps);
    return { ...section, steps, count: steps.length,
      open: wanted ? !folded.has(section.key) : open.has(section.key) };
  });
  const firstService = found.find((section) => section.family === "service");
  if (firstService) firstService.caption = true;
  return found;
}
