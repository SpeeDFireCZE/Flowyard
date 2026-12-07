// SPDX-License-Identifier: AGPL-3.0-or-later
// The owner, 7. 12.: the editor keeps a person's unsaved changes as a draft on the server, a moment after the last
// change; back as saved (Undo to the saved content, or a save), the draft goes.
import { describe, expect, test, vi } from "vitest";
import { createDraftKeeper, fitsLeaving } from "./draftKeeper.js";

function keeper(hadDraft = false) {
  const calls = [];
  const kept = createDraftKeeper({
    keep: async (content, base) => { calls.push(["keep", content, base]); return { status: 200 }; },
    discard: async () => { calls.push(["discard"]); return { status: 204 }; },
    delay: 500, hadDraft,
  });
  return { kept, calls };
}

describe("a workflow's draft (the owner, 7. 12.)", () => {
  test("kept a moment after the last change, the newest content once", async () => {
    vi.useFakeTimers();
    const { kept, calls } = keeper();
    kept.changed({ dirty: true, content: { n: 1 }, base: 3 });
    kept.changed({ dirty: true, content: { n: 2 }, base: 3 });
    expect(calls).toEqual([]);
    await vi.advanceTimersByTimeAsync(600);
    expect(calls).toEqual([["keep", { n: 2 }, 3]]);
    vi.useRealTimers();
  });

  test("back as saved, the draft goes; never one that was not there", async () => {
    vi.useFakeTimers();
    const fresh = keeper();
    fresh.kept.changed({ dirty: false, content: {}, base: 3 });
    await vi.advanceTimersByTimeAsync(600);
    expect(fresh.calls).toEqual([]);
    const restored = keeper(true);  // the editor opened with a draft
    restored.kept.changed({ dirty: false, content: {}, base: 3 });
    await vi.advanceTimersByTimeAsync(600);
    expect(restored.calls).toEqual([["discard"]]);
    vi.useRealTimers();
  });

  test("a save ends what was waiting", async () => {
    vi.useFakeTimers();
    const { kept, calls } = keeper();
    kept.changed({ dirty: true, content: { n: 1 }, base: 3 });
    kept.saved();
    await vi.advanceTimersByTimeAsync(600);
    expect(calls).toEqual([]);
    vi.useRealTimers();
  });

  test("a save or Discard while a draft is on its way takes it back once it lands (review of 7. 12.)", async () => {
    vi.useFakeTimers();
    const calls = [];
    let land;
    const kept = createDraftKeeper({
      keep: (content) => { calls.push(["keep", content]); return new Promise((done) => { land = done; }); },
      discard: async () => { calls.push(["discard"]); return { status: 204 }; },
      delay: 500,
    });
    kept.changed({ dirty: true, content: { n: 1 }, base: 3 });
    await vi.advanceTimersByTimeAsync(600);  // the PUT is on its way
    const settled = kept.saved();  // the save ended the draft on the server meanwhile
    land({ status: 200 });  // ...and the PUT lands after it
    await settled;
    expect(calls).toEqual([["keep", { n: 1 }], ["discard"]]);
    expect(kept.holds()).toBe(false);
    vi.useRealTimers();
  });

  test("knows whether the server holds a draft, for the page being left (review of 7. 12.)", async () => {
    vi.useFakeTimers();
    const { kept } = keeper();
    expect(kept.holds()).toBe(false);
    kept.changed({ dirty: true, content: { n: 1 }, base: 3 });
    await vi.advanceTimersByTimeAsync(600);
    expect(kept.holds()).toBe(true);
    kept.changed({ dirty: false, content: {}, base: 3 });  // Undo back to the saved content, not yet sent
    expect(kept.holds()).toBe(true);
    await vi.advanceTimersByTimeAsync(600);
    expect(kept.holds()).toBe(false);
    expect(keeper(true).kept.holds()).toBe(true);
    vi.useRealTimers();
  });

  test("what a closing page can send is measured in bytes, not in letters (review of 7. 12.)", () => {
    expect(fitsLeaving({ text: "a".repeat(50000) })).toBe(true);
    expect(fitsLeaving({ text: "ř".repeat(40000) })).toBe(false);  // 40 000 letters, 80 000 bytes
    expect(fitsLeaving({ text: "a".repeat(70000) })).toBe(false);
    expect(fitsLeaving("ř".repeat(40000))).toBe(false);  // a body already as text (the maker of custom steps)
    expect(fitsLeaving('"'.repeat(35000))).toBe(true);  // measured as it goes, not stringified again
  });
});
