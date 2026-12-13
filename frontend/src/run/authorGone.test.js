// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { afterSave } from "./authorGone.js";

test("a save to an environment ends its asking, not the other's (plan 82)", () => {
  expect(afterSave(["uat", "production"], "uat")).toEqual(["production"]);
  expect(afterSave(["production"], "uat")).toEqual(["production"]);
  expect(afterSave(["uat"], "uat")).toEqual([]);
  expect(afterSave(undefined, "production")).toEqual([]);
});
