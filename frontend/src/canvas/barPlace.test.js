// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from "vitest";
import { placeBar } from "./barPlace.js";

const canvas = { top: 100, left: 0, right: 520 };

test("a bar inside the canvas stays where it is", () => {
  expect(placeBar({ top: 300, left: 100, right: 300 }, canvas)).toEqual({ shift: 0, below: false });
});

test("a bar over the right or left edge moves in, one with no room above goes below the step", () => {
  expect(placeBar({ top: 300, left: 400, right: 600 }, canvas)).toEqual({ shift: -84, below: false });
  expect(placeBar({ top: 300, left: -50, right: 150 }, canvas)).toEqual({ shift: 54, below: false });
  expect(placeBar({ top: 90, left: 100, right: 300 }, canvas)).toEqual({ shift: 0, below: true });
});
