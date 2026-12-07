// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker's stages (plan 61; the owner, 7. 12.: nobody knows yet what is where): the order one thinks about a step
// in, what each stage says first, which stage a problem of the draft belongs to, and the step's window as the
// workflow's author will see it (drawn from the draft as it is, valid or not).
import { NAME } from "./draft.js";

// An expression as the texts show it (built here: a {{ }} in a text would be taken for its placeholders)
export const expression = (inside) => `${"{{"} ${inside} ${"}}"}`;

export const STAGES = [
  { key: "what", label: "What the step does",
    intro: "Start with what the step is: the name the editor's list shows, one sentence on what it does, and an icon. "
      + "For example: Cloudflare, Lists the zones and purges the cache. The id and the version, under More, tell it "
      + "apart from other steps and from its own later versions." },
  { key: "fields", label: "What the person using it fills in",
    intro: "Fields are the boxes in the step's window that whoever uses the step fills in, such as Cloudflare's Zone "
      + "ID. In the blocks you use a field as {example}. A step that always does the same needs no field.",
    values: { example: expression("params.zone") } },
  { key: "connect", label: "Where it connects and how it signs in",
    intro: "Say which hosts the step may reach, for each protocol its blocks use, such as api.cloudflare.com: it "
      + "reaches nothing else. When the service wants a token or a password, choose the kind of credential: whoever "
      + "uses the step chooses one of theirs, and the step never holds it." },
  { key: "does", label: "What it does",
    intro: "An operation is one thing the step can do, such as List the zones. It is a list of blocks that run in "
      + "order for each item: call an address, read a file, run a script… What a block gives back is {answer} in the "
      + "next one; an Items block says what goes out of the step.",
    values: { answer: expression("answer") } },
  { key: "try", label: "Try and install",
    intro: "Run an operation once, now, with your own credential, and see what each block sent and got; nothing is "
      + "kept. When it works, install it: the step then is in the list of steps of every workflow." },
];

const PARTS = { fields: "fields", allowed: "connect", credential: "connect", operations: "does", scripts: "does" };

// The stage a problem of the draft belongs to, by the part the server names (custom_steps/format.py).
export function stageOf(part) {
  return PARTS[part] || "what";
}

export function problemsBy(problems) {
  const counts = Object.fromEntries(STAGES.map((one) => [one.key, 0]));
  for (const problem of problems || []) counts[stageOf(problem.part)] += 1;
  return counts;
}

// The window of the step as its author sees it with `operation` chosen: the operations to choose from (when more
// than one), the fields that operation shows, the sign-in (required when a block signs in). Fields without a name or
// a kind yet are left out.
export function previewOf(data, operation) {
  const operations = (data.operations || []).filter((one) => one && one.name);
  const chosen = operations.find((one) => one.name === operation) || operations[0];
  const showing = new Set(chosen?.fields || []);
  const fields = (data.fields || []).filter((field) => field && NAME.test(field.name || "") && field.kind
    && showing.has(field.name));
  const signs = operations.some((one) => (one.blocks || []).some((block) => block?.sign_in === true
    || ["smb", "ftp", "ssh", "sql", "email"].includes(block?.use)));
  return {
    name: data.name || "", description: data.description || "",
    operations: operations.length > 1 ? operations.map((one) => ({ name: one.name, label: one.label || one.name })) : [],
    operation: chosen?.name || "",
    fields,
    signIn: data.credential?.kind ? { kind: data.credential.kind, required: signs } : null,
  };
}
