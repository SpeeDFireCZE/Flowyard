// SPDX-License-Identifier: AGPL-3.0-or-later
// The addresses of a Webhook step (spec 2026-11-29-flowyard-webhook-addresses-design.md; plan 18):
// test (the editor's content, once, while one listens), UAT and production (the versions saved
// there, while they are on), from the instance's public address and the step's path folded as the
// server folds it (no "/" at the ends, lower case). None without a path.
const PREFIXES = [["test", "webhook-test"], ["uat", "webhook-uat"], ["production", "webhook"]];
// a Form start's (plan 29): its form at each address
export const FORM_PREFIXES = [["test", "form-test"], ["uat", "form-uat"], ["production", "form"]];

export function addresses(origin, path, switches, prefixes = PREFIXES) {
  const folded = String(path || "").trim().replace(/^\/+|\/+$/g, "").toLowerCase();
  if (!folded) return [];
  const base = String(origin || "").replace(/\/+$/, "");
  return prefixes.map(([kind, prefix]) => ({
    kind, url: `${base}/${prefix}/${folded}`, off: kind === "test" ? false : !switches?.[kind],
  }));
}
