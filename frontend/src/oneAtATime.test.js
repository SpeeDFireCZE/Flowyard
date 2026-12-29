// SPDX-License-Identifier: AGPL-3.0-or-later
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { oneAtATime } from "./oneAtATime.js";

// A server that answers when told to: `asked` holds what each call asked for, `answer(came)` ends the oldest one that waits.
function server() {
  const [asked, waiting] = [[], []];
  let value = null;
  const seen = [];
  const calls = oneAtATime(async ({ isStale, isLast }) => {
    asked.push(value);
    const came = await new Promise((done, failed) => waiting.push({ done, failed }));
    seen.push([came, isStale(), isLast]);
    return came;
  });
  const settle = () => vi.advanceTimersByTimeAsync(0);
  return { asked, seen, calls, write(one, wait = 300) { value = one; calls.ask(wait); },
    async answer(came = true) { waiting.shift().done(came); await settle(); }, async lose() { waiting.shift().failed(new Error("lost")); await settle(); } };
}

describe("what is asked for as a person writes", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it("goes out once they stop for a while, one call at a time, and after it the last one", async () => {
    const { asked, seen, write, answer } = server();
    write("a");
    await vi.advanceTimersByTimeAsync(200);
    write("b");
    await vi.advanceTimersByTimeAsync(299);
    expect(asked).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(asked).toEqual(["b"]);
    for (const one of ["c", "d", "e", "f"]) {
      write(one);
      await vi.advanceTimersByTimeAsync(400);
    }
    expect(asked).toEqual(["b"]);
    await answer();
    expect([asked, seen]).toEqual([["b", "f"], [[true, true, false]]]);
    await answer();
    await vi.advanceTimersByTimeAsync(60_000);
    expect([asked, seen[1]]).toEqual([["b", "f"], [true, false, false]]);
  });

  it("one refused or broken off is asked for again, a few times", async () => {
    const said = vi.spyOn(console, "error").mockImplementation(() => {});
    const { asked, seen, write, answer, lose } = server();
    write("a", 0);
    await vi.advanceTimersByTimeAsync(0);
    for (const wait of [700, 1400, 2100]) {
      await (wait === 1400 ? lose() : answer(false));
      const before = asked.length;
      await vi.advanceTimersByTimeAsync(wait - 1);
      expect(asked).toHaveLength(before);
      await vi.advanceTimersByTimeAsync(1);
      expect(asked).toHaveLength(before + 1);
    }
    await answer(false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect([asked, seen.map(([, , isLast]) => isLast)]).toEqual([["a", "a", "a", "a"], [false, false, true]]);
    expect(said.mock.calls.map(([error]) => error.message)).toEqual(["lost"]);
    said.mockRestore();
    write("b"); // and what is written then
    await vi.advanceTimersByTimeAsync(300);
    await answer();
    write("c", 0);
    await vi.advanceTimersByTimeAsync(0);
    expect([asked.slice(4), seen.at(-1)]).toEqual([["b", "c"], [true, false, true]]);
  });

  it("nothing more once it is stopped", async () => {
    const { asked, seen, calls, write, answer } = server();
    write("a", 0);
    await vi.advanceTimersByTimeAsync(0);
    write("b");
    calls.stop();
    await answer();
    write("c");
    await vi.advanceTimersByTimeAsync(60_000);
    expect([asked, seen]).toEqual([["a"], [[true, true, false]]]);
  });
});
