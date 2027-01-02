// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's calls of Flowyard's API, with the session of the page (writes send X-Flowyard, as
// every API write must). A read gives what was asked for or throws (Refused: its status and body, for saving.whyRefused);
// send() gives every answer as {status, body}, status 0 when none of Flowyard's came.
import { parseExact } from "./exact.js";

const MOST_SECONDS = 60;
const SLOWEST = 5000;  // letters a second that a line carries at least: a large workflow is not given up on its way

export class Refused extends Error {
  constructor({ status, body }) {
    super(`refused: ${status}`);
    Object.assign(this, { status, body });
  }
}

// What an answer holds, undefined when it is no JSON: a page of a proxy in front.
function parsed(text) {
  try {
    return parseExact(text);
  } catch {
    return undefined;
  }
}

export async function send(method, url, body, { keepalive = false, seconds = MOST_SECONDS } = {}) {
  const text = body === undefined ? undefined : JSON.stringify(body);
  const person = globalThis.document?.documentElement.dataset.person;  // whom the page was made for (web/session_middleware.py)
  const late = new AbortController();  // no AbortSignal.timeout: Safari before 16 has none
  const timer = keepalive ? null : setTimeout(() => late.abort(), (seconds + (text?.length ?? 0) / SLOWEST) * 1000);
  try {
    const answer = await fetch(url, {
      method, credentials: "same-origin", keepalive, body: text,
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-Flowyard": "1",
        ...(person && { "X-Flowyard-Person": person }) },
      signal: keepalive ? undefined : late.signal,
    });
    const found = parsed(await answer.text());
    if (found === undefined && answer.ok && answer.status !== 204) return { status: 0, body: {} };
    return { status: answer.status, body: found ?? {} };
  } catch {
    return { status: 0, body: {} };
  } finally {
    clearTimeout(timer);
  }
}

async function read(url) {
  const answer = await send("GET", url);
  if (answer.status !== 200) throw new Refused(answer);
  return answer.body;
}

export const api = {
  nodeTypes: () => read("/api/v1/node-types"),
  // A field's choices loaded from the service with the step's credential (plan 67): [{value, label}]
  async lookup(workflow, type, param, credential, params) {
    const query = new URLSearchParams({ workflow, type, param, credential, params: JSON.stringify(params) });
    return read(`/api/v1/lookups?${query}`);  // {choices, more: whether the service has more of them}
  },
  definition: (workflow) => read(`/api/v1/workflows/${workflow}/definition`),
  version: (workflow, number) => read(`/api/v1/workflows/${workflow}/versions/${number}`),
  versions: (workflow) => read(`/api/v1/workflows/${workflow}/versions`),  // the saved ones, the newest first (plan 30)
  // What a field's value gives for the first item of a step's input in a run (plan 18): {ran, result, error}; `asked`:
  // {value, run, node, now} (preview.js). Of {values, conditions, item} in place of the value (plans 91, 92): {ran, items, results, conditions}.
  preview: (workflow, asked) => send("POST", `/api/v1/workflows/${workflow}/expression-preview`, asked),
  // A start step's Action on failure (plan 17): {choices: [{id, name}], chosen: {step: {workflow, name, problem}}}.
  failureWorkflows: (workflow) => read(`/api/v1/workflows/${workflow}/failure-workflows`),
  callableWorkflows: (workflow) => read(`/api/v1/workflows/${workflow}/callable-workflows`), // Run a workflow (plan 20)
  approvers: (workflow) => read(`/api/v1/workflows/${workflow}/approvers`), // Approval's people (plan 35)
  variables: (workflow) => read(`/api/v1/workflows/${workflow}/variables`), // the project's variables (plan 36)
  // the credentials the person may use for a step's slot (plan 21)
  usableCredentials: (workflow, types) => read(`/api/v1/workflows/${workflow}/credentials?types=${encodeURIComponent(types.join(","))}`),
  // A new credential from the editor (plan 25): the form for a slot, the secrets of a vault (names only), making it.
  credentialForm: (workflow, types) => read(`/api/v1/workflows/${workflow}/credential-form?types=${encodeURIComponent(types.join(","))}`),
  vaultSecrets: (store, project, workflow) => read(`/credentials/secrets?store=${encodeURIComponent(store)}` +
    `&project=${encodeURIComponent(project)}&workflow=${encodeURIComponent(workflow)}`),
  createCredential: (body) => send("POST", "/api/v1/credentials", body),
  // The name and password a Form start asks for (plan 29): {username, password_set}, and setting them.
  formLogin: (workflow, node) => read(`/api/v1/workflows/${workflow}/form-login/${encodeURIComponent(node)}`),
  saveFormLogin: (workflow, node, body) => send("PUT", `/api/v1/workflows/${workflow}/form-login/${encodeURIComponent(node)}`,
    body),
  // The looks of an Email received step at its mailbox (TODO, 3. 12.): {looks: {environment: {...}}}.
  mailLooks: (workflow, node) => read(`/api/v1/workflows/${workflow}/mail-looks/${encodeURIComponent(node)}`),
  // The tokens of a Webhook step that requires one (plan 28): {tokens: {production, uat}}, and a new one.
  webhookTokens: (workflow, node) => read(`/api/v1/workflows/${workflow}/webhook-tokens/${encodeURIComponent(node)}`),
  // a Jira: event step's webhook in each environment (plan 70): {production: {state, problem}, uat: …}
  jiraHooks: (workflow, node) => read(`/api/v1/workflows/${workflow}/jira-hooks/${encodeURIComponent(node)}`),
  // a webhook Flowyard could not remove from Jira, forgotten once removed there by hand (review of plans 69-73)
  forgetJiraHook: (workflow, node, environment) =>
    send("POST", `/api/v1/workflows/${workflow}/jira-hooks/${encodeURIComponent(node)}/forget`, { environment }),
  ensureWebhookTokens: (workflow, node) =>
    send("PUT", `/api/v1/workflows/${workflow}/webhook-tokens/${encodeURIComponent(node)}`, {}),
  renewWebhookToken: (workflow, node, environment) =>
    send("POST", `/api/v1/workflows/${workflow}/webhook-tokens/${encodeURIComponent(node)}`, { environment }),
  save: (workflow, body) => send("POST", `/api/v1/workflows/${workflow}/save`, body),
  // a person's unsaved changes of the workflow (the owner, 7. 12.); `page` {name, revision, knows}: which open page keeps
  // them (keeper.js); keepalive: the page is being left
  readDraft: (workflow) => read(`/api/v1/workflows/${workflow}/draft`),
  keepDraft: (workflow, body, keepalive = false) => send("PUT", `/api/v1/workflows/${workflow}/draft`, body,
    { keepalive, seconds: 20 }),
  discardDraft: (workflow, { name, revision, knows }, keepalive = false) => send("DELETE",
    `/api/v1/workflows/${workflow}/draft?${new URLSearchParams({ page: name, revision, ...(knows !== null && { knows }) })}`,
    undefined, { keepalive, seconds: 20 }),
  // what the content still misses, by step, as it is built (plan 57)
  check: (workflow, definition) => send("POST", `/api/v1/workflows/${workflow}/check`, { definition }),
  // the Code step's syntax as it is written (plan 81): {line, column, message} or null; null too when it cannot tell
  async codeCheck(code, mode) {
    const { status, body } = await send("POST", "/api/v1/code/check", { code, mode });
    return status === 200 ? body.problem : null;
  },
  // a Schedule's cron in words and its next five runs (plan 63): {zone, says, runs} or {error} (said in words);
  // another answer is {error: ""}
  async nextRuns(cron) {
    const { status, body } = await send("POST", "/api/v1/schedule/next-runs", { cron });
    return status === 200 || status === 422 ? body : { error: "" };
  },
  // pinned data, kept with the workflow (plan 53)
  pins: (workflow) => read(`/api/v1/workflows/${workflow}/pins`),
  // fromRun: the run it was taken from, said in the audit (security review of 1.1.2, M2)
  pin: (workflow, node, outputs, fromRun = null) => send("PUT",
    `/api/v1/workflows/${workflow}/pins/${encodeURIComponent(node)}`, { outputs, from_run: fromRun }),
  unpin: (workflow, node) => send("DELETE", `/api/v1/workflows/${workflow}/pins/${encodeURIComponent(node)}`),
  // the newest run, `otherThan` that one, that gave a step's whole output (plan 75): {status, body: {run, at}}, run null when none did
  lastRunOf(workflow, node, otherThan = null) {
    const query = otherThan ? `?other_than=${otherThan}` : "";
    return send("GET", `/api/v1/workflows/${workflow}/pins/${encodeURIComponent(node)}/last-run${query}`);
  },
};

// Listening for a call of a Webhook step's test address (plan 18): listen, read, stop.
export const webhookTests = {
  listen: (workflow, body) => send("POST", `/api/v1/workflows/${workflow}/test-webhook`, body),
  state: (workflow) => read(`/api/v1/workflows/${workflow}/test-webhook`),
  stop: (workflow) => send("DELETE", `/api/v1/workflows/${workflow}/test-webhook`),
};

// Runs (design of runs, B3, B7): start one of the editor's content, read one and a step's data.
export const runs = {
  start: (workflow, body) => send("POST", `/api/v1/workflows/${workflow}/runs`, body),
  read: (run) => read(`/api/v1/runs/${run}`),
  // One that is followed: {run: null when it could not be read, isGone: whether it was deleted meanwhile}
  async look(id) {
    try {
      return { run: await runs.read(id), isGone: false };
    } catch (error) {
      return { run: null, isGone: error.status === 404 };
    }
  },
  // The person's newest run of the editor's content, debug or not (plan 26); 204 when none.
  async editorRun(workflow) {
    const { status, body } = await send("GET", `/api/v1/workflows/${workflow}/editor-run`);
    return status === 200 ? body : null;
  },
  // Stop a run: a queued one at once, a running one at its next step (review of plan 16, I2).
  cancel: (run) => send("POST", `/api/v1/runs/${run}/cancel`, {}),
  // Answer the request a run waits for, in place (plan 35): {status, body}.
  answer: (run, answer, comment) => send("POST", `/api/v1/runs/${run}/approval`, { answer, comment: comment || null }),
  step: (run, node) => read(`/api/v1/runs/${run}/steps/${encodeURIComponent(node)}`),
  // The runs of a workflow, newest first (plan 16, Task 4): {items, total, page, pages}.
  list: (workflow, { status = "", environment = "", page = 1 } = {}) => {
    const query = new URLSearchParams({ page: String(page) });
    if (status) query.set("status", status);
    if (environment) query.set("environment", environment);
    return read(`/api/v1/workflows/${workflow}/runs?${query}`);
  },
};
