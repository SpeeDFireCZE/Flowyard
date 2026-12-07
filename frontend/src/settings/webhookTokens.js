// SPDX-License-Identifier: AGPL-3.0-or-later
// The tokens of a Webhook step that requires one (plan 28; the owner, 30. 11.): Flowyard makes them, one for
// production and one for UAT and the test address; the step's panel shows them to an editor of the workflow,
// and one who only reads it sees that the step requires a token.
export const ENVIRONMENTS = ["production", "uat"];

// "none": the step requires no token; "tokens": an editor sees them; "required": a reader sees only that.
export function panelOf(node, locked) {
  const auth = node?.params?.auth || (node?.params?.require_token === true ? "token" : "none");  // plan 40
  if (auth !== "token") return "none";
  return locked ? "required" : "tokens";
}

// The step's tokens by environment, those missing made by the server (the switch just turned on, a copy of a
// workflow): one call, and the pair the server keeps (two windows at once see the same; review of plan 28, I4).
export async function ensureTokens(api, workflow, node) {
  return said(await api.ensureWebhookTokens(workflow, node)).tokens || {};
}

// A new token for the environment (the old one stops working at once), then what the server keeps: another
// editor's New token at the same moment shows here too, never a token no longer valid.
export async function renewAndRead(api, workflow, node, environment) {
  said(await api.renewWebhookToken(workflow, node, environment));
  return (await api.webhookTokens(workflow, node)).tokens || {};
}

// An answer of the API, or its refusal in its own words.
function said(answer) {
  if (answer.status !== 200) {
    throw new Error(answer.body?.message || answer.body?.problems?.[0]?.message || `${answer.status}`);
  }
  return answer.body || {};
}
