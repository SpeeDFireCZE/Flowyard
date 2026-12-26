// SPDX-License-Identifier: AGPL-3.0-or-later
// Unsaved work kept on the server: a workflow's draft (the owner, 7. 12.) and a step being made (plan 60).
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { createKeeper, fitsLeaving, guardLeaving } from "./keeper.js";

// A page with `content` (null: as saved) and a server that holds one draft and names it by its page and number, as
// workflow_drafts.py does; `answers`: what it says instead, one by one.
function page({ knows = null, content = null, server = { revision: knows }, name = "me" } = {}) {
  const now = { content, calls: [], states: [], answers: [], waiting: [], slow: false };
  const answer = (call, taken) => {
    now.calls.push(call);
    const said = now.answers.shift();
    const land = () => {
      if (said instanceof Error) throw said;
      if (said) return said;
      const { page: from } = call;
      const [by, number] = (server.revision ?? ":").split(":");
      if (server.revision !== null && server.revision !== from.knows && !(by === name && number < from.revision)) {
        return { status: 409, body: { revision: server.revision } };
      }
      Object.assign(server, { revision: taken ? `${name}:${from.revision}` : null, data: call.data });
      return taken ? { status: 200, body: { revision: server.revision } } : { status: 204, body: {} };
    };
    return now.slow ? new Promise((done) => now.waiting.push(() => done(land()))) : Promise.resolve().then(land);
  };
  now.server = server;
  now.keeper = createKeeper({ read: () => now.content, keep: (data, from) => answer({ data, page: from }, true),
    drop: (from) => answer({ data: null, page: from }, false), knows, delay: 500, again: 3000,
    onState: ({ name, status }) => now.states.push(status ? `${name} ${status}` : name) });
  now.change = (next) => { now.content = next; now.keeper.changed(); };
  return now;
}

const soon = (ms = 500) => vi.advanceTimersByTimeAsync(ms);

describe("unsaved work", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  test("goes a moment after the last change, the newest content once, each call with its number", async () => {
    const now = page();
    now.change({ n: 1 });
    now.change({ n: 2 });
    expect(now.calls).toEqual([]);
    await soon();
    now.change({ n: 3 });
    await soon();
    expect(now.calls).toEqual([{ data: { n: 2 }, page: { revision: 1, knows: null } },
      { data: { n: 3 }, page: { revision: 2, knows: "me:1" } }]);
    expect(now.states.at(-1)).toBe("kept");
    now.change({ n: 3 });  // the same again (a change taken back): nothing to send
    await soon();
    expect(now.calls.length).toBe(2);
  });

  test("back as saved, what the server holds goes; never one that was not there", async () => {
    const now = page();
    now.change(null);
    await soon();
    expect(now.calls).toEqual([]);
    now.change({ n: 1 });
    await soon();
    now.change(null);
    await soon();
    expect(now.calls.at(-1)).toEqual({ data: null, page: { revision: 2, knows: "me:1" } });
    now.change({ n: 2 });
    await soon();
    expect(now.calls.at(-1).page).toEqual({ revision: 3, knows: null });
  });

  test("what is not taken is said, asked about when the page is left, and tried again by itself", async () => {
    const now = page();
    now.answers = [{ status: 200, body: { revision: "me:1" } }, { status: 401 }, new Error("no network")];
    now.change({ n: 1 });
    await soon();
    now.change({ n: 2 });
    await soon();
    expect(now.states.at(-1)).toBe("failed 401");
    expect(now.keeper.leaving()).toMatchObject({ data: { n: 2 }, asks: true });
    now.change({ n: 3 });
    expect(now.states.at(-1)).toBe("failed 401");  // it goes on standing there
    await soon();
    expect(now.states.at(-1)).toBe("failed");
    await soon(6000);
    expect(now.states.at(-1)).toBe("kept");
    expect(now.server.data).toEqual({ n: 3 });
    expect(now.keeper.leaving()).toBe(null);
  });

  test("a call that fails is tried ever less often, one that is too large only once it is another one", async () => {
    const now = page();
    now.answers = Array.from({ length: 9 }, () => ({ status: 500 }));
    now.change({ n: 1 });
    await soon(500 + 3000 + 6000 + 12000);
    expect(now.calls.length).toBe(4);
    await soon(24000 + 48000 + 60000 + 60000);
    expect(now.calls.length).toBe(8);
    now.answers = [{ status: 413 }];
    await soon(60000);
    await soon(600000);
    expect([now.calls.length, now.states.at(-1)]).toEqual([9, "failed 413"]);
    now.change({ n: 2 });
    await soon();
    expect(now.states.at(-1)).toBe("kept");
  });

  test("what the server holds though nothing is unsaved goes with the first change of the page", async () => {
    const now = page({ knows: "phone:3" });
    now.keeper.changed();
    await soon();
    expect(now.calls).toEqual([{ data: null, page: { revision: 1, knows: "phone:3" } }]);
  });

  test("two pages: neither writes over the other's work, and either may take over", async () => {
    const server = { revision: null };
    const desk = page({ server, name: "desk" });
    const phone = page({ server, name: "phone" });
    desk.change({ by: "desk" });
    await soon();
    phone.change({ by: "phone" });
    await soon();
    expect(phone.states.at(-1)).toBe("elsewhere");
    phone.change({ by: "phone, more" });
    await soon(10000);
    expect(phone.calls.length).toBe(1);  // nothing more goes
    expect(server.data).toEqual({ by: "desk" });
    expect(phone.keeper.leaving().asks).toBe(true);
    await phone.keeper.takeOver();
    expect(server.data).toEqual({ by: "phone, more" });
    desk.change({ by: "desk, more" });
    await soon();
    expect(desk.states.at(-1)).toBe("elsewhere");
    expect(server.data).toEqual({ by: "phone, more" });
  });

  test("pages whose numbers meet: what another one made since is not what this one knows", async () => {
    const server = { revision: null };
    const phone = page({ server, name: "phone" });
    for (const n of [1, 2, 3]) {
      phone.change({ n });
      await soon();
    }
    server.revision = null;  // the desk opened it and saved it; opened anew there
    const desk = page({ server, name: "desk" });
    for (const n of [1, 2, 3]) {
      desk.change({ by: "desk", n });
      await soon();
    }
    phone.change({ by: "phone" });
    await soon();
    expect([phone.states.at(-1), server.data]).toEqual(["elsewhere", { by: "desk", n: 3 }]);
  });

  test("a page hidden while a save is on its way goes on", async () => {
    const now = page();
    await now.keeper.hold();
    now.change({ n: 1 });
    expect(await now.keeper.flush()).toBe(false);  // it turned round without end, and the page was dead
    expect(now.calls).toEqual([]);
    now.keeper.release(false);
    await soon(0);
    expect(now.server.data).toEqual({ n: 1 });
  });

  test("a save waits for what is on its way, and a change made meanwhile is kept after it", async () => {
    const now = page();
    now.slow = true;
    now.change({ n: 1 });
    await soon();
    const begun = vi.fn();
    now.keeper.hold().then(begun);
    await soon(0);
    expect(begun).not.toHaveBeenCalled();
    now.waiting.shift()();
    await soon(0);
    expect(begun).toHaveBeenCalledWith({ revision: 2, knows: "me:1" });
    now.change({ n: 2 });  // while the save is on its way
    await soon(5000);
    expect(now.calls.length).toBe(1);
    now.slow = false;
    now.server.revision = null;  // the save ended the draft
    now.keeper.release(true);
    now.keeper.changed();
    await soon();
    expect(now.calls.at(-1)).toEqual({ data: { n: 2 }, page: { revision: 3, knows: null } });
  });

  test("a refused save leaves the draft and what waited", async () => {
    const now = page();
    now.change({ n: 1 });
    await now.keeper.hold();
    now.keeper.release(false);
    await soon(0);
    expect(now.calls).toEqual([{ data: { n: 1 }, page: { revision: 2, knows: null } }]);
  });

  test("a page being left sends what no call has brought there yet", async () => {
    const now = page({ knows: "me:4", content: { n: 1 } });
    expect(now.keeper.leaving()).toBe(null);
    now.content = { n: 2 };  // typed, and not told yet
    expect(now.keeper.leaving()).toEqual({ data: { n: 2 }, page: { revision: 1, knows: "me:4" }, asks: false, flying: false });
    now.slow = true;
    now.change({ n: 2 });
    await soon();  // on its way: the page's end may break it off
    expect(now.keeper.leaving()).toMatchObject({ data: { n: 2 }, asks: false, flying: true });
    now.content = null;
    expect(now.keeper.leaving()).toMatchObject({ data: null });
  });

  test("flush keeps everything now, a second time after a failure too", async () => {
    const now = page();
    now.answers = [{ status: 500 }];
    now.change({ n: 1 });
    expect(await now.keeper.flush()).toBe(false);
    expect(await now.keeper.flush()).toBe(true);
    expect(await now.keeper.flush()).toBe(true);
    expect(now.calls.length).toBe(2);
    now.slow = true;
    now.change({ n: 2 });
    const all = now.keeper.flush();
    now.change({ n: 3 });
    now.waiting.shift()();
    await soon(0);
    now.waiting.shift()();
    expect(await all).toBe(true);
    expect(now.server.data).toEqual({ n: 3 });
  });

  test("a server that counts for itself (the maker's drafts): each call goes on with the number it was given", async () => {
    const seen = [];
    let number = 7;
    const work = { name: "a" };
    const keeper = createKeeper({ read: () => work, knows: number, delay: 800, onKept: ({ problems }) => seen.push(problems),
      keep: async (data, { knows }) => {
        if (knows !== number) return { status: 409, body: { error: "changed" } };
        number += 3;
        return { status: 200, body: { revision: number, problems: data.name } };
      } });
    work.name = "ab";
    keeper.changed();
    await soon(800);
    work.name = "abc";
    expect(await keeper.flush()).toBe(true);  // typed, and the page has not said so yet
    expect([seen, number]).toEqual([["ab", "abc"], 13]);
    number = 50;  // somebody else saved it
    work.name = "mine";
    keeper.changed();
    expect([await keeper.flush(), keeper.leaving().asks]).toEqual([false, true]);
  });

  test("what a closing page can send is measured in bytes, not in letters (review of 7. 12.)", () => {
    expect(fitsLeaving({ text: "a".repeat(50000) })).toBe(true);
    expect(fitsLeaving({ text: "ř".repeat(40000) })).toBe(false);  // 40 000 letters, 80 000 bytes
    expect(fitsLeaving({ text: "a".repeat(70000) })).toBe(false);
  });
});

describe("a page left with unsaved work", () => {
  function browser() {
    const heard = {};
    const target = { addEventListener: (kind, on) => { heard[kind] = on; } };
    vi.stubGlobal("window", target);
    vi.stubGlobal("document", { ...target, visibilityState: "visible" });
    const leave = () => {
      const event = { preventDefault: vi.fn() };
      heard.beforeunload(event);
      return event.preventDefault.mock.calls.length > 0;
    };
    return { heard, leave };
  }
  const guard = (left, more = {}) => {
    const { heard, leave } = browser();
    const send = vi.fn(async () => {});
    const flush = vi.fn();
    guardLeaving({ keeper: () => (left === undefined ? null : { leaving: () => left, flush }), send, ...more });
    return { heard, leave, send, flush };
  };
  afterEach(() => { vi.unstubAllGlobals(); });

  test("sends it once and asks only when it would not be taken, is too large, or nobody keeps it", () => {
    const all = guard(null);
    expect([all.leave(), all.send.mock.calls.length]).toEqual([false, 0]);  // kept: a larger one no longer asks at every leaving
    const some = guard({ data: { n: 1 }, page: {}, asks: false });
    expect(some.leave()).toBe(false);
    some.heard.pagehide();  // the same leaving: iOS sends only this one
    expect(some.send).toHaveBeenCalledTimes(1);
    const refused = guard({ data: { n: 1 }, page: {}, asks: true });
    expect([refused.leave(), refused.send.mock.calls.length]).toEqual([true, 1]);
    const large = guard({ data: "x".repeat(70000), page: {}, asks: false });
    expect([large.leave(), large.send.mock.calls.length]).toEqual([true, 0]);
    expect(guard(undefined, { unkept: () => true }).leave()).toBe(true);  // the draft could not be read yet
    expect(guard(undefined).leave()).toBe(false);
    expect(guard(null, { unkept: () => true }).leave()).toBe(true);  // kept, but for a text that is no value yet
    const flying = { data: { n: 1 }, page: {}, asks: false, flying: true };
    expect([guard(flying).leave(), guard(flying, { inOrder: true }).leave()]).toEqual([false, true]);
    const gone = guard({ data: null, page: {}, asks: false });  // back as saved: what the server holds goes
    expect([gone.leave(), gone.send.mock.calls.length]).toEqual([false, 1]);
  });

  test("a page that is only hidden keeps its work the usual way; the field being typed into first", () => {
    const before = vi.fn();
    const { heard, flush } = guard(null, { before });
    heard.visibilitychange();
    expect(flush).not.toHaveBeenCalled();
    document.visibilityState = "hidden";
    heard.visibilitychange();
    expect([before.mock.calls, flush.mock.calls.length]).toEqual([[[true]], 1]);  // it stays: so does the keyboard
  });
});
