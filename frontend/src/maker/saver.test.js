// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test, vi } from "vitest";
import { createSaver } from "./saver.js";
import { blockKey } from "./draft.js";

function server() {
  let revision = 1;
  const sent = [];
  const waiting = [];
  return {
    sent, waiting,
    send(data, sentRevision) {
      sent.push({ data: JSON.parse(JSON.stringify(data)), revision: sentRevision });
      return new Promise((resolve) => waiting.push(() => {
        if (sentRevision !== revision) resolve({ status: 409 });
        else {
          revision += 1;
          resolve({ status: 200, body: { revision, problems: [] } });
        }
      }));
    },
  };
}

describe("the maker's saves (review of plan 60, I1)", () => {
  test("a change while a save is on its way waits for it, then goes with the new revision", async () => {
    vi.useFakeTimers();
    const api = server();
    const states = [];
    const data = { name: "a" };
    const saver = createSaver({ send: api.send, revision: 1, delay: 800, data: () => data, onState: (one) => states.push(one) });
    saver.changed();
    await vi.advanceTimersByTimeAsync(800);
    expect(api.sent.length).toBe(1);
    data.name = "ab";
    saver.changed();
    await vi.advanceTimersByTimeAsync(800);
    expect(api.sent.length).toBe(1);  // one at a time
    api.waiting.shift()();
    await vi.advanceTimersByTimeAsync(0);
    expect(api.sent.length).toBe(2);
    expect(api.sent[1]).toEqual({ data: { name: "ab" }, revision: 2 });
    api.waiting.shift()();
    await vi.advanceTimersByTimeAsync(0);
    expect(states.at(-1)).toBe("saved");
    expect(states).not.toContain("conflict");
    vi.useRealTimers();
  });

  test("flush waits for the save on its way and for what changed since", async () => {
    vi.useFakeTimers();
    const api = server();
    const data = { name: "a" };
    const saver = createSaver({ send: api.send, revision: 1, delay: 800, data: () => data, onState: () => {} });
    saver.changed();
    await vi.advanceTimersByTimeAsync(800);
    data.name = "b";
    saver.changed();
    const flushed = saver.flush();
    api.waiting.shift()();
    await vi.advanceTimersByTimeAsync(0);
    api.waiting.shift()();
    expect(await flushed).toBe(true);
    expect(api.sent.map((one) => one.data.name)).toEqual(["a", "b"]);
    vi.useRealTimers();
  });

  test("a save refused as changed meanwhile stops the saves", async () => {
    const api = server();
    const states = [];
    const saver = createSaver({ send: api.send, revision: 5, delay: 0, data: () => ({}), onState: (one) => states.push(one) });
    const flushed = saver.flush(true);
    api.waiting.shift()();
    expect(await flushed).toBe(false);
    expect(states.at(-1)).toBe("conflict");
  });

  test("a block keeps its key when it is moved", () => {
    const one = { use: "http" };
    const two = { use: "http" };
    expect(blockKey(one)).toBe(blockKey(one));
    expect(blockKey(one)).not.toBe(blockKey(two));
  });
});
