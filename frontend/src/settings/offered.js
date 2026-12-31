// SPDX-License-Identifier: AGPL-3.0-or-later
// A field that offers values (plan 64; the owner, 8. 12.): the server sends a param's `suggestions` as
// [{value, label}] (the window of plan 91 with a `hint`, the value a field has); the field lists them under it, narrowed by
// what is typed, and anything else may still be typed (an expression too). A value of only whitespace (a CSV's tab) is shown
// by its name, never as an invisible character, and its name typed is the value.
import { partsOf } from "./inputFields.js";

export const SHOWN = 50; // the most options drawn at once (some 600 time zones: typing narrows them)

function blank(value) {
  return typeof value === "string" && value.length > 0 && value.trim() === "";
}

// {items, more}: from the start when not narrowed; else those whose value, label or hint holds `text`, in any case (for a
// field of several names, plan 65: what follows the last comma between them).
export function offeredItems(param, text, narrowed, several = false) {
  const typed = String(text ?? "");
  const names = several ? partsOf(typed).map((one) => one.name) : [typed.trim()];
  const chosen = new Set(names.slice(0, -1));
  const all = (param.suggestions || []).filter((one) => !chosen.has(String(one.value).trim()));  // a name chosen: not again
  const wanted = names.at(-1).toLowerCase();
  const holds = (one) => [one.value, one.label, one.hint ?? ""].some((some) => String(some).toLowerCase().includes(wanted));
  const found = narrowed && wanted ? all.filter(holds) : all;
  return { items: found.slice(0, SHOWN), more: Math.max(0, found.length - SHOWN) };
}

// What the field shows of a stored value.
export function shownValue(param, value) {
  if (blank(value)) {
    const named = (param.suggestions || []).find((one) => one.value === value);
    if (named) return named.label;
  }
  return String(value ?? "");
}

// The value of what was typed: the name of a whitespace value is that value; anything else as typed.
export function typedValue(param, text) {
  const wanted = String(text ?? "").trim().toLowerCase();
  const named = (param.suggestions || []).find((one) => blank(one.value) && one.label.toLowerCase() === wanted);
  return named ? named.value : String(text ?? "");
}
