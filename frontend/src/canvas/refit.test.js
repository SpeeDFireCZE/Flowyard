// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { readerMoved, shouldRefit } from "./refit.js";

describe("the canvas fits the flow again when the screen turns (plan 53)", () => {
  test("a phone turned, or the window resized much, fits it again while the reader has not moved it", () => {
    expect(shouldRefit({ width: 390, height: 700 }, { width: 760, height: 360 }, false)).toBe(true);
    expect(shouldRefit({ width: 1000, height: 700 }, { width: 600, height: 700 }, false)).toBe(true);
  });

  test("a small change, or a canvas the reader moved, stays as it is", () => {
    expect(shouldRefit({ width: 1000, height: 700 }, { width: 980, height: 690 }, false)).toBe(false);
    expect(shouldRefit({ width: 390, height: 700 }, { width: 390, height: 320 }, false)).toBe(false); // the keyboard
    expect(shouldRefit({ width: 390, height: 700 }, { width: 760, height: 360 }, true)).toBe(false);
    expect(shouldRefit(null, { width: 760, height: 360 }, false)).toBe(false); // the first size: the opening's fit
    expect(shouldRefit({ width: 0, height: 0 }, { width: 760, height: 360 }, false)).toBe(false); // hidden before
  });
});

describe("what counts as the reader moving the canvas (review of plans 51-54, M6)", () => {
  test("a view that changed between the start and the end of a move by the reader; not a tap", () => {
    const at = { x: 10, y: 20, zoom: 1 };
    expect(readerMoved({ event: {}, viewport: at }, { event: {}, viewport: { ...at, x: 40 } })).toBe(true);
    expect(readerMoved({ event: {}, viewport: at }, { event: {}, viewport: { ...at, zoom: 1.2 } })).toBe(true);
    expect(readerMoved({ event: {}, viewport: at }, { event: {}, viewport: { ...at } })).toBe(false); // a tap
    expect(readerMoved({ event: null, viewport: at }, { event: null, viewport: { ...at, x: 40 } })).toBe(false); // a fit
  });
});
