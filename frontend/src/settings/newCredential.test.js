// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { STALE, bodyOf, emptyTyped, fieldsOf, keepListed, latestOnly, problemsByField } from "./newCredential.js";

const description = {
  may_create: true, reason: null, project: { id: 3, name: "Finance" }, workflow: { id: 7, name: "Invoices" },
  stores: [{ id: 2, name: "Company Vault" }],
  kinds: [
    { kind: "bearer", label: "Bearer token", hosts: true,
      fields: [{ name: "token", label: "Token", input: "password", choices: null, hint: null, referable: true }] },
    { kind: "smtp", label: "Email (SMTP)", hosts: false,
      fields: [{ name: "host", label: "Host", input: "text", choices: null, hint: null, referable: false },
               { name: "security", label: "Security", input: "choice", choices: [["starttls", "STARTTLS"], ["tls", "TLS"]],
                 hint: null, referable: false },
               { name: "password", label: "Password", input: "password", choices: null, hint: null, referable: true }] },
  ],
};

describe("a new credential from the editor (plan 25, Task 2)", () => {
  test("begins in the place an admin chose (the owner, 7. 12.)", () => {
    expect(emptyTyped({ ...description, store_default: "2" }).store).toBe("2");
    expect(emptyTyped({ ...description, store_default: "9" }).store).toBe("");  // a connection not offered: Flowyard
  });

  test("shows the fields of the chosen kind only", () => {
    expect(fieldsOf(description, "smtp").map((field) => field.name)).toEqual(["host", "security", "password"]);
    expect(fieldsOf(description, "nonsense")).toEqual([]);
  });

  test("begins with the first kind, nothing typed and each list's first choice", () => {
    const typed = emptyTyped(description);
    expect(typed.kind).toBe("bearer");
    expect(typed.whole).toBe(false);
    expect(typed.store).toBe("");
    expect(typed.production.security).toBe("starttls");
    expect(typed.production.token).toBe("");
    expect(typed.refs).toEqual({ production: { token: "", password: "" }, uat: { token: "", password: "" } });  // "No" chosen
  });

  test("sends only the chosen kind's values, whatever was typed for another (Review Focus 2)", () => {
    const typed = emptyTyped(description);
    typed.name = "Mail";
    typed.production.token = "typed-for-bearer";
    typed.production_hosts = "api.example.com";
    typed.kind = "smtp";
    typed.production.host = "mail.example.com";
    typed.production.password = "s3cret";
    const body = bodyOf(description, typed);
    expect(body).toEqual({ project: 3, name: "Mail", type: "smtp",
                           production: { host: "mail.example.com", security: "starttls", password: "s3cret" },
                           uat: null, production_hosts: "", uat_hosts: "", uat_uses_production: false,
                           workflow: 7, store: null, references: null });
  });

  test("a UAT only with a value typed in it, the whole project without the workflow, a vault and its secrets", () => {
    const typed = emptyTyped(description);
    typed.name = "Api";
    typed.whole = true;
    typed.store = "2";
    typed.refs.production.token = "shared#token";
    typed.production.token = "ignored-for-the-reference";
    typed.uat.token = "uat-tok";
    typed.uat_hosts = "uat.example.com";
    const lists = { production: ["shared#token"], uat: [] };
    const body = bodyOf(description, typed, lists);
    expect(body.workflow).toBe(null);
    expect(body.store).toBe(2);
    expect(body.production).toEqual({ token: "" });
    expect(body.uat).toEqual({ token: "uat-tok" });
    expect(body.uat_hosts).toBe("uat.example.com");
    expect(body.references).toEqual({ production: { token: "shared#token" } });
    typed.store = "";  // Flowyard: no secret of a vault goes
    expect(bodyOf(description, typed, lists).references).toBe(null);
    expect(bodyOf(description, typed, lists).production).toEqual({ token: "ignored-for-the-reference" });
    const mail = emptyTyped(description);
    mail.kind = "smtp";  // a list's choice alone is no UAT
    expect(bodyOf(description, mail).uat).toBe(null);
  });

  test("a secret no longer listed is not sent: the value typed goes instead (review of plan 25, I1)", () => {
    const typed = emptyTyped(description);
    typed.store = "2";
    typed.refs.production.token = "workflow#token";
    typed.production.token = "typed-tok";
    expect(bodyOf(description, typed, { production: ["project#token"], uat: [] }).references).toBe(null);
    expect(bodyOf(description, typed, { production: ["project#token"], uat: [] }).production).toEqual({ token: "typed-tok" });
    expect(bodyOf(description, typed, null).references).toBe(null);  // the list not there (yet, or failed)
    keepListed(typed, { production: ["project#token"], uat: [] });
    expect(typed.refs.production.token).toBe("");  // the list shows No, as it is
    typed.refs.production.token = "project#token";
    keepListed(typed, { production: ["project#token"], uat: [] });
    expect(typed.refs.production.token).toBe("project#token");
    keepListed(typed, null);
    expect(typed.refs.production.token).toBe("");
  });

  test("puts each problem under its field, one of no field at the top", () => {
    const shown = ["name", "type", "store", "workflow", "production.token", "production_hosts"];
    expect(problemsByField([{ field: "name", message: "Fill this in." },
                            { field: "production.token", message: "Fill this in." },
                            { field: "production.token", message: "Too long." },
                            { field: "uat.user", message: "Odd." }, { field: null, message: "No." }], shown))
      .toEqual({ name: ["Fill this in."], "production.token": ["Fill this in.", "Too long."], "": ["Odd.", "No."] });
  });

  test("keeps only the answer of the latest call (Review Focus 3)", async () => {
    const waiting = [];
    const ask = latestOnly((value) => new Promise((resolve) => waiting.push(() => resolve(value))));
    const first = ask("older");
    const second = ask("newer");
    const none = latestOnly(() => null);
    expect(await none()).toBe(null);  // a call that asks nothing counts as the latest too
    waiting[1]();
    waiting[0]();
    expect(await second).toBe("newer");
    expect(await first).toBe(STALE);
  });
});
