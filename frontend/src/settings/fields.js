// SPDX-License-Identifier: AGPL-3.0-or-later
// What the fields of the settings window read and write (design of the editor, E2), by the kind
// of the parameter (flowyard/nodes/base.py): text, number, switch, choice, pairs, json, conditions, choices
// (several ticked, kept as the text "mon, wed" in the choices' order: Schedule's chosen days, 3. 12.).
// fromField answers {value} or, when what was typed is no value of that kind, {value: the old
// value, problem: a text key}; the window shows the problem at the field.
export const NOT_JSON = "This is no valid JSON.";
export const NOT_A_NUMBER = "This is no number.";

export function toField(param, value) {
  // a parameter the step does not have (a definition saved before it existed, or written by the API): its
  // default, as the server takes it (merged_params); null is a value emptied on purpose
  if (value === undefined) value = param.default;
  if (param.kind === "number" || param.kind === "workflow") return value === null || value === undefined ? "" : String(value);
  if (param.kind === "json") return value === null || value === undefined ? "" : JSON.stringify(value, null, 2);
  if (param.kind === "switch") return Boolean(value);
  if (param.kind === "pairs" || param.kind === "conditions") return Array.isArray(value) ? value : [];
  if (param.kind === "choices") {
    return inChoiceOrder(param, String(value ?? "").split(",").map((one) => one.trim().toLowerCase()));
  }
  return value ?? "";
}

// The values of `ticked` that are choices of the parameter, in the choices' order.
function inChoiceOrder(param, ticked) {
  const chosen = new Set(ticked);
  return (param.choices || []).map((choice) => choice.value).filter((one) => chosen.has(one));
}

// Whether a field applies (3. 12.): each choice its shown_when names holds one of the values; a choice not set
// counts as its default, as the server takes it.
export function shown(param, params, values) {
  return Object.entries(param.shown_when || {}).every(([name, allowed]) => {
    const choice = (params || []).find((one) => one.name === name);
    const value = values?.[name] === undefined ? choice?.default : values[name];
    if (choice?.kind === "choices") {  // one of several ticked (plan 30: Notify's channels)
      return String(value || "").split(",").map((one) => one.trim()).some((one) => allowed.includes(one));
    }
    return allowed.includes(value);
  });
}

export function fromField(param, typed, old) {
  switch (param.kind) {
    case "number": {
      if (String(typed).trim() === "") return { value: null };
      const number = Number(typed);
      return Number.isFinite(number) ? { value: number } : { value: old, problem: NOT_A_NUMBER };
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
      try {
        return { value: JSON.parse(typed) };
      } catch {
        return { value: old, problem: NOT_JSON };
      }
    }
    default:
      return { value: typed };
  }
}

export function addRow(param, rows) {
  const row = param.kind === "conditions"
    ? { left: "", operator: (param.choices || [])[0]?.value ?? "equals", right: "" }
    : { name: "", value: "" };
  return [...(rows || []), row];
}

export function setRow(rows, index, key, value) {
  return rows.map((row, at) => (at === index ? { ...row, [key]: value } : row));
}

export function removeRow(rows, index) {
  return rows.filter((_row, at) => at !== index);
}
