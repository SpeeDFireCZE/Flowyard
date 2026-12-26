// SPDX-License-Identifier: AGPL-3.0-or-later
// The values ticked in a list: the project's variables a step reads (plan 36), the people an Approval asks (plan 35), a
// step's choices.
export const VARIABLE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
export const PERSON = /^(user|group)-[1-9][0-9]*$/;

// Those of `values` that are of the pattern `fits`, in order, each once.
export function onceEach(values, fits) {
  return [...new Set((values || []).filter((one) => typeof one === "string" && fits.test(one)))];
}

// `chosen` with `values` ticked, each once, or without them.
export function ticked(chosen, values, on) {
  return on ? [...new Set([...chosen, ...values])] : chosen.filter((one) => !values.includes(one));
}
