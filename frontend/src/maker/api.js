// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker's calls of the drafts' API (plan 60; web/api/custom_step_drafts.py), with the page's session; writes send
// X-Flowyard, as every API write must. A call answers {status, body}.
const BASE = "/api/v1/custom-steps/drafts";

async function call(method, url, body, keepalive = false) {
  const answer = await fetch(url, {
    method, credentials: "same-origin", keepalive,
    headers: { Accept: "application/json", ...(method === "GET" ? {} : { "Content-Type": "application/json", "X-Flowyard": "1" }) },
    body: method === "GET" || method === "DELETE" ? undefined : JSON.stringify(body ?? {}),
  });
  const found = await answer.json().catch(() => null);
  return { status: answer.status, body: found };
}

export const makerApi = {
  read: (id) => call("GET", `${BASE}/${id}`),
  // keepalive: the page is being left (what was typed last still goes)
  save: (id, data, revision, keepalive = false) => call("PUT", `${BASE}/${id}`, { data, revision }, keepalive),
  preview: (id) => call("POST", `${BASE}/${id}/preview`),
  credentials: (id) => call("GET", `${BASE}/${id}/credentials`),
  tryIt: (id, body) => call("POST", `${BASE}/${id}/try`, body),
  install: (id) => call("POST", `${BASE}/${id}/install`),
  remove: (id) => call("DELETE", `${BASE}/${id}`),
  nodeTypes: () => call("GET", "/api/v1/node-types"),
  exportHref: (id) => `${BASE}/${id}/export`,
};
