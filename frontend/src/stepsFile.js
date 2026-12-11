// SPDX-License-Identifier: AGPL-3.0-or-later
// Steps from a file and to one (plan 78; the owner, 11. 12. 2026): the chosen steps downloaded as a workflow's file
// (the server makes it as an export: never a credential, with the settings no address), and a file's steps read by the
// server (checked as an import, without credentials) for the editor to paste them.
import { t } from "./texts.js";

export const MAX_BYTES = 2 * 1024 * 1024;  // the server's (workflow_files.MAX_BYTES)

function headers() {
  return { "Content-Type": "application/json", Accept: "application/json", "X-Flowyard": "1" };
}

function problemOf(body) {
  return (body?.problems || []).map((problem) => problem.message).join(" ") || t("Something went wrong. Try again later.");
}

// {name, blob} of the chosen steps' file, or {problem}
export async function chosenFile(workflow, definition, structureOnly) {
  const answer = await fetch(`/api/v1/workflows/${workflow}/steps-file`, { method: "POST",
    credentials: "same-origin", headers: headers(),
    body: JSON.stringify({ definition, structure_only: structureOnly }) });
  if (answer.status !== 200) return { problem: problemOf(await answer.json().catch(() => ({}))) };
  const said = /filename="([^"]+)"/.exec(answer.headers.get("Content-Disposition") || "");
  return { name: said ? said[1] : "steps.flowyard-workflow.json", blob: await answer.blob() };
}

// The file saved by the browser, as a link's download does.
export function download({ name, blob }) {
  const address = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement("a"), { href: address, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(address), 1000);
}

// {definition} of a file's steps, or {problem}: too big, no JSON, or none the server takes (said in its words).
export async function readFile(file) {
  if (file.size > MAX_BYTES) return { problem: t("The file is too big: 2 MB at most.") };
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch {
    return { problem: t("This is no workflow file of Flowyard.") };
  }
  const answer = await fetch("/api/v1/steps-file/read", { method: "POST", credentials: "same-origin",
    headers: headers(), body: JSON.stringify({ file: data }) });
  const body = await answer.json().catch(() => ({}));
  return answer.status === 200 ? { definition: body.definition } : { problem: problemOf(body) };
}
