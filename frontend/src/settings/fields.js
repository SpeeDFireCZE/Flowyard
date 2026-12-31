// SPDX-License-Identifier: AGPL-3.0-or-later
// What the fields of the settings window read and write (design of the editor, E2), by the kind
// of the parameter (flowyard/nodes/base.py): text, number, switch, choice, pairs, json, conditions, choices
// (several ticked, kept as the text "mon, wed" in the choices' order: Schedule's chosen days, 3. 12.).
// fromField answers {value} or, when what was typed is no value of that kind, {value: the old
// value, problem: a text key}; the window shows the problem at the field.
import { changesIn, parseExact } from "../exact.js";
import { usesPicker } from "./choicesPicker.js";
import { hasExpression, parts } from "./expressions.js";
export const NOT_JSON = "This is no valid JSON.";
export const LONG_NUMBER = "Write a whole number of more than 15 digits in quotes: this browser changes its last digits.";
export const NOT_A_NUMBER = "This is no number.";
export const NOT_ALONE = "Write a number, or a single value such as {{ json.seconds }}.";

const LISTS = ["pairs", "conditions", "rows", "form_fields", "data_fields"];

export function toField(param, value) {
  // a parameter the step does not have (a definition saved before it existed, or written by the API): its
  // default, as the server takes it (merged_params); null is a value emptied on purpose
  if (value === undefined) value = param.default;
  if (param.kind === "number" || param.kind === "workflow") return value === null || value === undefined ? "" : String(value);
  if (param.kind === "json") return value === null || value === undefined ? "" : JSON.stringify(value, null, 2);
  if (param.kind === "switch") return Boolean(value);
  if (LISTS.includes(param.kind)) return Array.isArray(value) ? value : [];
  if (param.kind === "choices") {
    return inChoiceOrder(param, String(value ?? "").split(",").map((one) => one.trim().toLowerCase()));
  }
  return value ?? "";
}

// The values of `ticked` that are choices of the parameter, in the choices' order. A long list picked from a panel
// (plan 73) keeps one no longer a choice (an older or newer definition), after them: its chip shows it and a tick
// never drops it (review of plans 69-73).
function inChoiceOrder(param, ticked) {
  const chosen = new Set(ticked);
  const known = (param.choices || []).map((choice) => choice.value);
  const kept = usesPicker(param) ? [...chosen].filter((one) => one && !known.includes(one)) : [];
  return [...known.filter((one) => chosen.has(one)), ...kept];
}

// Whether a field applies (3. 12.): each choice its shown_when names holds one of the values; a choice not set
// counts as its default, as the server takes it.
export function shown(param, params, values) {
  const when = param.shown_when;  // a list (plan 70): shown when any of its conditions holds
  return Array.isArray(when) ? when.some((one) => holds(one, params, values)) : holds(when || {}, params, values);
}

function holds(when, params, values) {
  return Object.entries(when).every(([name, allowed]) => {
    const choice = (params || []).find((one) => one.name === name);
    const value = values?.[name] === undefined ? choice?.default : values[name];
    if (choice?.kind === "choices") {  // one of several ticked (plan 30: Notify's channels)
      return String(value || "").split(",").map((one) => one.trim()).some((one) => allowed.includes(one));
    }
    return allowed.includes(value);
  });
}

// The address a text field's value goes after (plan 71: Akamai's API host before a call's path): the host of the
// credential chosen in the slot `address_of` names, as the usable credentials of that slot give it; "" without one.
export function addressOf(param, node, usable) {
  if (!param.address_of) return "";
  const chosen = node?.credentials?.[param.address_of];
  const host = (usable?.[param.address_of] || []).find((one) => one.id === chosen)?.host;
  return host ? `https://${host}` : "";
}

// A number as people write it, 0,5 and 10 000 too; null for none, and for 1,250: that is a thousand to some, and one and a quarter to others.
const NUMBER = /^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:e[+-]?\d+)?$/i;
const UNSURE = /^[+-]?[1-9]\d{0,2},\d{3}$/;
export function numberIn(text) {
  const written = text.trim().replace(/(\d)[ \u00a0\u202f](?=\d{3}(?!\d))/g, "$1");
  const number = NUMBER.test(written) && !UNSURE.test(written) ? Number(written.replace(",", ".")) : NaN;
  return Number.isFinite(number) ? number : null;
}

// What the step says of a number it does not take (`range`: the lowest, the highest, the sentence; `whole`), "" of one it does and of no number.
// `chosen`: the unit beside it, where the range is of another one (`unit`).
export function outOfRange({ range, whole, unit }, value, chosen) {
  if (!range || typeof value !== "number") return "";
  const [low, high, why] = range;
  const all = value * (unit?.of[chosen] ?? 1);
  return all < low || all > high || (whole && !Number.isInteger(value)) ? why : "";
}

// The unit a number has, as it is chosen beside it; undefined for one that has none
export function unitOf({ unit }, params, values) {
  return unit && (values?.[unit.param] ?? params.find(({ name }) => name === unit.param)?.default);
}

// One {{ }} and nothing beside it
function isExpression(text) {
  const [only, ...more] = parts(text);
  return only.expr && !more.length && only.text.endsWith("}}") && !!only.text.slice(2, -2).trim();
}

export function fromField(param, typed, old) {
  switch (param.kind) {
    case "number": {
      const text = String(typed).trim();
      if (text === "") return { value: null };
      if (param.expression && hasExpression(text)) return isExpression(text) ? { value: text } : { value: old, problem: NOT_ALONE };
      const number = numberIn(text);
      return number === null ? { value: old, problem: NOT_A_NUMBER } : { value: number };
    }
    case "switch":
      return { value: Boolean(typed) };
    case "workflow": { // its id (plan 20)
      const id = Number(typed);
      return String(typed).trim() === "" || !Number.isInteger(id) || id < 1 ? { value: null } : { value: id };
    }
    case "choice":
      return { value: (param.choices || []).some((choice) => choice.value === typed) ? typed : old };
    case "choices":
      return { value: inChoiceOrder(param, Array.isArray(typed) ? typed : []).join(", ") };
    case "json": {
      if (String(typed).trim() === "") return { value: null };
      if (changesIn(typed)) return { value: old, problem: LONG_NUMBER };
      try {
        return { value: parseExact(typed) };
      } catch {
        return { value: old, problem: NOT_JSON };
      }
    }
    default:
      return { value: typed };
  }
}

// One more row of a name and a value (a new condition: preview.js conditionIn).
export function addRow(rows) {
  return [...rows, { name: "", value: "" }];
}

export function setRow(rows, index, key, value) {
  return rows.map((row, at) => (at === index ? { ...row, [key]: value } : row));
}

export function removeRow(rows, index) {
  return rows.filter((_row, at) => at !== index);
}

// The row at `index` moved by `step` (-1 up, 1 down); at an end, the rows as they were.
export function moveRow(rows, index, step) {
  const to = index + step;
  if (to < 0 || to >= rows.length) return rows;
  const moved = [...rows];
  [moved[index], moved[to]] = [moved[to], moved[index]];
  return moved;
}

// `base` when it is not among `taken`, else with the first number free ("field_2").
export function numbered(base, taken) {
  if (!taken.includes(base)) return base;
  let number = 2;
  while (taken.includes(`${base}_${number}`)) number += 1;
  return `${base}_${number}`;
}

// The step's "Fill in for" menus (plan 64) shown at the field `name`: those whose first field, in the step's order, it is.
export function fillInsAt(type, name) {
  const order = (type.params || []).map((param) => param.name);
  return (type.fill_ins || []).filter((fill) => {
    const first = Object.keys(fill.values).sort((one, other) => order.indexOf(one) - order.indexOf(other))[0];
    return first === name;
  });
}
