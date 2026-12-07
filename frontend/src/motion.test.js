// SPDX-License-Identifier: AGPL-3.0-or-later
import { afterEach, describe, expect, it, vi } from "vitest";
import { moves, moveFor } from "./motion.js";

function page(motion, reduce) {
  vi.stubGlobal("document", { documentElement: { dataset: motion ? { motion } : {} } });
  vi.stubGlobal("window", { matchMedia: (query) => ({ matches: reduce && query.includes("reduce") }) });
}

describe("motion as the account chose (the owner, 7. 12.)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("follows the system when the account did not choose", () => {
    page(null, false);
    expect(moves()).toBe(true);
    page(null, true);
    expect(moves()).toBe(false);
  });

  it("an account's on and off win over the system", () => {
    page("on", true);
    expect(moves()).toBe(true);
    page("off", false);
    expect(moves()).toBe(false);
  });

  it("gives a movement's length, or none", () => {
    page("off", false);
    expect(moveFor(200)).toBe(0);
    page("on", false);
    expect(moveFor(200)).toBe(200);
  });
});
