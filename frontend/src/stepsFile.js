// SPDX-License-Identifier: AGPL-3.0-or-later
// Steps from a file and to one (plan 78; the owner, 11. 12. 2026): the chosen steps downloaded as a workflow's file
// (the server makes it as an export: never a credential, with the settings no address), and a file's steps read by the
// server (checked as an import, without credentials) for the editor to paste them.
import { send } from "./api.js";
import { parseExact } from "./exact.js";
import { whyRefused } from "./saving.js";
import { t } from "./texts.js";

const MAX_BYTES = 2 * 1024 * 1024;  // the server's (web/body_limit.MAX_BODY_BYTES)

// {name, blob} of the file of `definition`, or {problem}: the workflow as it is shown (`whole`), or steps of it.
export async function fileOf(workflow, definition, { structureOnly, whole }) {
  const answer = await send("POST", `/api/v1/workflows/${workflow}/steps-file`, { definition, structure_only: structureOnly, whole });
  if (answer.status !== 200) return { problem: whyRefused(answer.status, answer.body) };
  return { name: answer.body.name, blob: new Blob([JSON.stringify(answer.body.file, null, 2)], { type: "application/json" }) };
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
    data = parseExact(await file.text());
  } catch {
    return { problem: t("This is no workflow file of Flowyard.") };
  }
  const answer = await send("POST", "/api/v1/steps-file/read", { file: data });
  return answer.status === 200 ? { definition: answer.body.definition }
    : { problem: whyRefused(answer.status, answer.body) };
}
