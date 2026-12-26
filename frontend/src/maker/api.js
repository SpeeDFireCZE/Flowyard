// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker's calls of the drafts' API (plan 60; web/api/custom_step_drafts.py), each answered {status, body}
// (../api.js: status 0 when no answer came).
import { send } from "../api.js";

const BASE = "/api/v1/custom-steps/drafts";
const MOST_TRY_SECONDS = 330;  // a script, or a call to a service that takes its time

export const makerApi = {
  read: (id) => send("GET", `${BASE}/${id}`),
  // keepalive: the page is being left (what was typed last still goes)
  save: (id, data, revision, keepalive = false) => send("PUT", `${BASE}/${id}`, { data, revision }, { keepalive }),
  preview: (id) => send("POST", `${BASE}/${id}/preview`, {}),
  credentials: (id) => send("GET", `${BASE}/${id}/credentials`),
  tryIt: (id, body) => send("POST", `${BASE}/${id}/try`, body, { seconds: MOST_TRY_SECONDS }),
  install: (id) => send("POST", `${BASE}/${id}/install`, {}),
  nodeTypes: () => send("GET", "/api/v1/node-types"),
  exportHref: (id) => `${BASE}/${id}/export`,
};
