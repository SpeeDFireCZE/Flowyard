// SPDX-License-Identifier: AGPL-3.0-or-later
// A new credential from the editor (plan 25, Task 2), its parts without the page: the form the server describes
// (GET /api/v1/workflows/{id}/credential-form), what was typed, and the body POST /api/v1/credentials takes.
// Only the chosen kind's values are sent; a secret field that takes a secret of the vault sends none of its own.

export const STALE = Symbol("an answer to an older call");
const ENVIRONMENTS = ["production", "uat"];

export function fieldsOf(description, kind) {
  return description.kinds.find((one) => one.kind === kind)?.fields || [];
}

function kindOf(description, kind) {
  return description.kinds.find((one) => one.kind === kind) || { hosts: false, fields: [] };
}

// Nothing typed: the first kind, the credential this workflow's, its values kept in Flowyard, each list at its
// first choice.
export function emptyTyped(description) {
  const values = () => {
    const found = {};
    for (const kind of description.kinds) {
      for (const field of kind.fields) {
        if (!(field.name in found)) found[field.name] = field.input === "choice" ? field.choices[0][0] : "";
      }
    }
    return found;
  };
  const refs = () => Object.fromEntries(description.kinds.flatMap((kind) => kind.fields)
    .filter((field) => field.referable).map((field) => [field.name, ""])); // "No: the value typed above"
  // the place an admin chose for new credentials, when the window offers it (the owner, 7. 12.); else Flowyard
  const place = String(description.store_default || "");
  const store = (description.stores || []).some((one) => String(one.id) === place) ? place : "";
  return { name: "", kind: description.kinds[0]?.kind || "", whole: false, store, production: values(),
           uat: values(), refs: { production: refs(), uat: refs() }, production_hosts: "", uat_hosts: "",
           uat_uses_production: false };
}

// A list's value the chosen kind does not offer becomes its first choice (two kinds offer other lists of one name).
export function fitChoices(description, typed) {
  for (const field of fieldsOf(description, typed.kind)) {
    if (field.input !== "choice") continue;
    for (const environment of ENVIRONMENTS) {
      if (!field.choices.some(([value]) => value === typed[environment][field.name])) {
        typed[environment][field.name] = field.choices[0][0];
      }
    }
  }
}

// A secret of the vault counts only while the vault's list for this scope has it (review of plan 25, I1).
function referenced(typed, environment, field, lists) {
  const ref = typed.refs[environment][field.name];
  return Boolean(typed.store) && field.referable && Boolean(ref) && Boolean(lists?.[environment]?.includes(ref));
}

// The secrets chosen that the new list (null: none) no longer has go back to No, as their lists show.
export function keepListed(typed, lists) {
  for (const environment of ENVIRONMENTS) {
    for (const [name, ref] of Object.entries(typed.refs[environment])) {
      if (ref && !lists?.[environment]?.includes(ref)) typed.refs[environment][name] = "";
    }
  }
}

function valuesOf(description, typed, environment, lists) {
  const values = {};
  for (const field of fieldsOf(description, typed.kind)) {
    let value = referenced(typed, environment, field, lists) ? "" : String(typed[environment][field.name] ?? "");
    if (field.input === "choice" && !field.choices.some(([choice]) => choice === value)) value = field.choices[0][0];
    values[field.name] = value;
  }
  return values;
}

// UAT is sent only with a value typed or a secret chosen in it (a list's choice alone is none).
function begun(description, typed, environment, lists) {
  return fieldsOf(description, typed.kind).some((field) => referenced(typed, environment, field, lists)
    || (field.input !== "choice" && String(typed[environment][field.name] ?? "") !== ""));
}

// `lists`: the secrets the vault listed for this scope ({production, uat}; null: none listed).
export function bodyOf(description, typed, lists = null) {
  const kind = kindOf(description, typed.kind);
  const references = {};
  for (const environment of ENVIRONMENTS) {
    for (const field of kind.fields) {
      if (referenced(typed, environment, field, lists)) {
        references[environment] = { ...references[environment], [field.name]: typed.refs[environment][field.name] };
      }
    }
  }
  return {
    project: description.project.id, name: typed.name, type: typed.kind,
    production: valuesOf(description, typed, "production", lists),
    uat: begun(description, typed, "uat", lists) ? valuesOf(description, typed, "uat", lists) : null,
    production_hosts: kind.hosts ? typed.production_hosts : "", uat_hosts: kind.hosts ? typed.uat_hosts : "",
    uat_uses_production: Boolean(typed.uat_uses_production),
    workflow: typed.whole ? null : description.workflow.id,
    store: typed.store ? Number(typed.store) : null,
    references: Object.keys(references).length ? references : null,
  };
}

// The problems of a refused save under their fields (`shown`: the fields the form draws); one of a field the form
// does not draw goes to the top ("").
export function problemsByField(problems, shown) {
  const found = {};
  for (const problem of problems || []) {
    const key = shown.includes(problem.field) ? problem.field : "";
    (found[key] ||= []).push(problem.message);
  }
  return found;
}

// A call whose answer counts only while no later call was made: an older one resolves to STALE.
export function latestOnly(ask) {
  let count = 0;
  return (...args) => {
    const mine = ++count;
    let pending;
    try {
      pending = Promise.resolve(ask(...args)); // asked at once, as the caller asks
    } catch (error) {
      pending = Promise.reject(error);
    }
    return pending.then(
      (answer) => (mine === count ? answer : STALE),
      (error) => {
        if (mine === count) throw error;
        return STALE;
      });
  };
}
