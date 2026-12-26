// SPDX-License-Identifier: AGPL-3.0-or-later
// The calls themselves: what counts as an answer, how long one is waited for, whom they are of (audit of 24. 12. 2026).
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { send } from "./api.js";

const calls = [];
let answer;
beforeEach(() => {
  vi.useFakeTimers();
  calls.length = 0;
  vi.stubGlobal("fetch", vi.fn((url, options) => {
    calls.push(options);
    return answer(options);
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
const said = (status, text) => async () => new Response(status === 204 ? null : text, { status });
// one that never answers, until it is given up
const silent = ({ signal }) => new Promise((_done, refuse) => { signal.addEventListener("abort", () => refuse(new Error("given up"))); });

test("an answer is Flowyard's: a sign-in page of a proxy in front, sent as 200, is none", async () => {
  answer = said(200, '{"version": 3}');
  expect(await send("POST", "/x", {})).toEqual({ status: 200, body: { version: 3 } });
  answer = said(204);
  expect(await send("DELETE", "/x")).toEqual({ status: 204, body: {} });
  answer = said(200, "<!DOCTYPE html><title>Sign in</title>");
  expect(await send("PUT", "/x", {})).toEqual({ status: 0, body: {} });
  answer = said(502, "<html>Bad gateway</html>");  // one that says how it is goes on as that
  expect(await send("PUT", "/x", {})).toEqual({ status: 502, body: {} });
});

test("a call is waited for as long as what it sends takes over a slow line, and then given up", async () => {
  answer = silent;
  const done = vi.fn();
  send("PUT", "/x", { code: "x".repeat(240000) }, { seconds: 20 }).then(done);
  await vi.advanceTimersByTimeAsync(60000);
  expect(done).not.toHaveBeenCalled();  // 236 KB at 9 KB a second were given up in the middle, again and again
  await vi.advanceTimersByTimeAsync(20000);
  expect(done).toHaveBeenCalledWith({ status: 0, body: {} });
  send("GET", "/x", undefined, { seconds: 20 }).then(done);
  await vi.advanceTimersByTimeAsync(20001);
  expect(done).toHaveBeenCalledTimes(2);
  send("PUT", "/x", {}, { keepalive: true });  // the page goes: nobody is there to give up
  expect(calls.at(-1).signal).toBeUndefined();
});

test("a page says whom it was made for: somebody else signed in meanwhile is not taken for them", async () => {
  answer = said(200, "{}");
  vi.stubGlobal("document", { documentElement: { dataset: { person: "7" } } });
  await send("GET", "/x");
  expect(calls.at(-1).headers["X-Flowyard-Person"]).toBe("7");
  vi.stubGlobal("document", { documentElement: { dataset: {} } });
  await send("GET", "/x");
  expect("X-Flowyard-Person" in calls.at(-1).headers).toBe(false);
});
