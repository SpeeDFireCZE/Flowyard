// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's tab in the address (plan 16, Task 4): /workflows/{id}/editor is the tab Editor,
// ?runs=1 the tab Runs, ?run=<id> (or a run's own address /workflows/{id}/runs/<id>) that run in it.
function runNumber(text) {
  return /^\d{1,10}$/.test(text || "") ? Number(text) : null;
}

export function tabFromLocation({ pathname, search }) {
  const own = /\/workflows\/\d+\/runs\/(\d+)\/?$/.exec(pathname || "");
  if (own) return { tab: "runs", run: runNumber(own[1]) };
  const query = new URLSearchParams(search || "");
  if (query.has("run")) return { tab: "runs", run: runNumber(query.get("run")) };
  if (query.get("runs") === "1" || query.get("embed") === "1") return { tab: "runs", run: null };
  return { tab: "edit", run: null };
}

// `embed`: the tab Runs framed in the workflow's page (plan 28c): it stays there and keeps embed=1.
export function locationOfTab(workflow, { tab, run }, embed = false) {
  const base = `/workflows/${workflow}/editor`;
  if (tab !== "runs" && !embed) return base;
  const address = run ? `${base}?run=${run}` : `${base}?runs=1`;
  return embed ? `${address}&embed=1` : address;
}
