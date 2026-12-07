// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { ensureTokens, panelOf, renewAndRead } from "./webhookTokens.js";

describe("the tokens of a Webhook step that requires one (plan 28, Task 4)", () => {
  test("what the panel shows: nothing without the switch, the tokens to an editor, a line to a reader", () => {
    expect(panelOf({ params: {} }, false)).toBe("none");
    expect(panelOf({ params: { require_token: false } }, false)).toBe("none");
    expect(panelOf({ params: { require_token: true } }, false)).toBe("tokens");
    expect(panelOf({ params: { require_token: true } }, true)).toBe("required");
    expect(panelOf({ params: { auth: "token" } }, false)).toBe("tokens");
    expect(panelOf({ params: { auth: "basic" } }, false)).toBe("none");
  });

  test("the tokens missing are made by the server once, and the pair it keeps is shown", async () => {
    const asked = [];
    const api = {
      ensureWebhookTokens: async (workflow, node) => {
        asked.push([workflow, node]);
        return { status: 200, body: { tokens: { production: "fy_wh_p", uat: "fy_wh_u" } } };
      },
    };
    expect(await ensureTokens(api, 7, "hook")).toEqual({ production: "fy_wh_p", uat: "fy_wh_u" });
    expect(asked).toEqual([[7, "hook"]]);
  });

  test("a new token shows what the server keeps afterwards", async () => {
    const api = {
      renewWebhookToken: async () => ({ status: 200, body: { environment: "uat", token: "fy_wh_mine" } }),
      webhookTokens: async () => ({ tokens: { production: "fy_wh_p", uat: "fy_wh_theirs" } }), // another editor's, later
    };
    expect(await renewAndRead(api, 7, "hook", "uat")).toEqual({ production: "fy_wh_p", uat: "fy_wh_theirs" });
  });

  test("a refusal is said, never a token made up", async () => {
    const api = {
      ensureWebhookTokens: async () => ({ status: 403, body: { message: "You may not edit this workflow." } }),
    };
    await expect(ensureTokens(api, 7, "hook")).rejects.toThrow("You may not edit this workflow.");
  });
});
