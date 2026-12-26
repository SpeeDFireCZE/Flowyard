// SPDX-License-Identifier: AGPL-3.0-or-later
// The addresses of a Webhook step (spec 2026-11-29-flowyard-webhook-addresses-design.md; plan 18):
// test (the editor's content, once, while one listens), UAT and production (the versions saved
// there, while they are on), from the instance's public address and the step's path folded as the
// server folds it (no "/" at the ends, lower case). None without a path.
const PREFIXES = [["test", "webhook-test"], ["uat", "webhook-uat"], ["production", "webhook"]];
// a Form start's (plan 29): its form at each address
const FORM_PREFIXES = [["test", "form-test"], ["uat", "form-uat"], ["production", "form"]];

// The starts that wait for a call or a send of their form: they have addresses, and a test address to listen on.
export function isCalled(type) {
  return type === "webhookTrigger" || type === "formTrigger";
}

export function foldedPath(path) {
  return String(path || "").trim().replace(/^\/+|\/+$/g, "").toLowerCase();
}

// A start's addresses: a Form's where its form is, any other's where a call goes.
export function addressesOf(origin, node, switches = {}) {
  const path = foldedPath(node.params?.path);
  if (!path) return [];
  const base = String(origin || "").replace(/\/+$/, "");
  return (node.type === "formTrigger" ? FORM_PREFIXES : PREFIXES).map(([kind, prefix]) => ({
    kind, url: `${base}/${prefix}/${path}`, off: kind !== "test" && !switches[kind],
  }));
}
