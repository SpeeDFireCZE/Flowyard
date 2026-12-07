// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { addresses } from "./webhook.js";

describe("the addresses of a Webhook step (plan 18, Task 2)", () => {
  test("test, UAT and production from the origin and the folded path, with the switches", () => {
    expect(addresses("https://flow.example/", " /Orders/New/ ", { uat: true, production: false })).toEqual([
      { kind: "test", url: "https://flow.example/webhook-test/orders/new", off: false },
      { kind: "uat", url: "https://flow.example/webhook-uat/orders/new", off: false },
      { kind: "production", url: "https://flow.example/webhook/orders/new", off: true },
    ]);
  });
  test("no address without a path", () => {
    expect(addresses("https://flow.example", "  / ", { uat: true, production: true })).toEqual([]);
    expect(addresses("https://flow.example", undefined, {})).toEqual([]);
  });
});
