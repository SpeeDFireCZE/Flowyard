// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { addressesOf } from "./webhook.js";

const webhook = (path) => ({ type: "webhookTrigger", params: { path } });

describe("the addresses of a start", () => {
  test("test, UAT and production from the origin and the folded path, with the switches", () => {
    expect(addressesOf("https://flow.example/", webhook(" /Orders/New/ "), { uat: true, production: false })).toEqual([
      { kind: "test", url: "https://flow.example/webhook-test/orders/new", off: false },
      { kind: "uat", url: "https://flow.example/webhook-uat/orders/new", off: false },
      { kind: "production", url: "https://flow.example/webhook/orders/new", off: true },
    ]);
  });
  test("no address without a path", () => {
    expect(addressesOf("https://flow.example", webhook("  / "), { uat: true, production: true })).toEqual([]);
    expect(addressesOf("https://flow.example", webhook(undefined))).toEqual([]);
  });
  test("a Form's take their own prefixes (plan 29)", () => {
    expect(addressesOf("https://f.example", { type: "formTrigger", params: { path: "/Orders/" } }, { production: true, uat: false })
      .map((row) => [row.kind, row.url, row.off])).toEqual([
      ["test", "https://f.example/form-test/orders", false],
      ["uat", "https://f.example/form-uat/orders", true],
      ["production", "https://f.example/form/orders", false]]);
  });
});
