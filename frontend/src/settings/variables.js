// SPDX-License-Identifier: AGPL-3.0-or-later
// The project's variables in a step's window (plan 36): Read variables ticks names, Write variable takes one.
const NAME = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

export function namesValue(chosen) {
  const kept = [];
  for (const one of chosen || []) {
    if (typeof one === "string" && NAME.test(one) && !kept.includes(one)) kept.push(one);
  }
  return kept;
}

export function ticked(chosen, name, on) {
  const kept = namesValue(chosen);
  return on ? namesValue([...kept, name]) : kept.filter((one) => one !== name);
}
