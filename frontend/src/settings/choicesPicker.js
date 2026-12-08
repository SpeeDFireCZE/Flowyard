// SPDX-License-Identifier: AGPL-3.0-or-later
// A long list of choices picked from a panel (plan 73; the owner, 8. 12.: Jira's events as a list of checkboxes was
// ugly): which params use it, the choices by groups as a search leaves them, and ticking several at once. The
// value stays the choices in their order; one no longer a choice (an older definition) is kept, after them.
const MANY = 8;

export function usesPicker(param) {
  return param.kind === "choices" && (Boolean(param.choice_groups?.length) || (param.choices?.length ?? 0) > MANY);
}

// [{label, items: [{value, label}]}]: the param's groups in their order, then the choices of no group (label "").
// A search keeps the choices whose label holds it; a group whose name holds it keeps all of its choices.
export function pickerGroups(param, query) {
  const wanted = String(query ?? "").trim().toLowerCase();
  const byValue = new Map((param.choices || []).map((choice) => [choice.value, choice]));
  const grouped = new Set();
  const groups = (param.choice_groups || []).map((group) => {
    const items = group.values.filter((value) => byValue.has(value)).map((value) => byValue.get(value));
    items.forEach((item) => grouped.add(item.value));
    return { label: group.label, items };
  });
  const rest = (param.choices || []).filter((choice) => !grouped.has(choice.value));
  if (rest.length) groups.push({ label: "", items: rest });
  return groups.map((group) => ({
    label: group.label,
    items: !wanted || group.label.toLowerCase().includes(wanted) ? group.items
      : group.items.filter((item) => item.label.toLowerCase().includes(wanted)),
  })).filter((group) => group.items.length);
}

// `values` ticked (on) or not; the result in the choices' order, unknown values kept after them.
export function setChosen(param, chosen, values, on) {
  const set = new Set(chosen);
  for (const value of values) {
    if (on) set.add(value);
    else set.delete(value);
  }
  const known = (param.choices || []).map((choice) => choice.value);
  return [...known.filter((value) => set.has(value)), ...[...set].filter((value) => !known.includes(value))];
}
