// SPDX-License-Identifier: AGPL-3.0-or-later
// The list of runs (review of plan 16: I4 stale answers, M5 a failed refresh, M6 a live run beyond
// the first page).
import { describe, expect, it } from "vitest";
import { createFeed } from "./feed.js";

function held() {
  const asked = [];
  const api = {
    page: (filters, page) => new Promise((resolve, reject) => asked.push({ filters, page, resolve, reject })),
    one: (id) => new Promise((resolve, reject) => asked.push({ one: id, resolve, reject })),
  };
  return { asked, api };
}

const run = (id, status = "success") => ({ id, status });
const page = (items, pages = 1) => ({ items, total: items.length, page: 1, pages });

describe("the list of runs", () => {
  it("drops an answer that came after a newer question", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    const first = feed.load(true);
    const second = feed.setFilters({ status: "error" });
    asked[1].resolve(page([run(6, "error"), run(4, "error")]));
    await second;
    asked[0].resolve(page([run(6, "error"), run(5), run(4, "error"), run(3)]));
    await first;
    expect(feed.state.items.map((item) => item.id)).toEqual([6, 4]);
  });

  it("keeps the runs it has when a refresh fails, and says so until one works", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    const loading = feed.load(true);
    asked[0].resolve(page([run(2), run(1)]));
    await loading;
    const failing = feed.load(true);
    asked[1].reject(new Error("down"));
    await failing;
    expect([feed.state.items.length, feed.state.failed]).toEqual([2, true]);
    const again = feed.load(true);
    asked[2].resolve(page([run(3), run(2), run(1)]));
    await again;
    expect([feed.state.items.length, feed.state.failed]).toEqual([3, false]);
  });

  it("reads again a live run that the first page no longer holds", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    let loading = feed.load(true);
    asked[0].resolve(page([run(60), run(59, "running")], 2));
    await loading;
    loading = feed.more();
    asked[1].resolve(page([run(10, "running"), run(9)], 2));
    await loading;
    loading = feed.load(true);
    asked[2].resolve(page([run(61), run(60), run(59)], 2));
    await Promise.resolve();
    await Promise.resolve();
    const one = asked.find((question) => question.one === 10);
    one.resolve(run(10, "success"));
    await loading;
    expect(feed.state.items.map((item) => [item.id, item.status])).toEqual(
      [[61, "success"], [60, "success"], [59, "success"], [10, "success"], [9, "success"]]);
    expect(feed.pause()).toBe(null);
  });

  it.each([[404, [61, 9]], [500, [61, 10, 9]]])("a live run beyond the first page that answers %i: gone it goes, else it stays", async (status, ids) => {
    const { asked, api } = held();
    const feed = createFeed(api);
    let loading = feed.load(true);
    asked[0].resolve(page([run(60)], 2));
    await loading;
    loading = feed.more();
    asked[1].resolve(page([run(10, "running"), run(9)], 2));
    await loading;
    loading = feed.load(true);
    asked[2].resolve(page([run(61)], 2));
    await Promise.resolve();
    await Promise.resolve();
    asked.find((question) => question.one === 10).reject(Object.assign(new Error("refused"), { status }));
    await loading;
    expect(feed.state.items.map((item) => item.id).filter((id) => id !== 60)).toEqual(ids);
  });

  it("looks again sooner while a run goes on than while one only waits for an answer, and not at all when none does", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    for (const [states, pause] of [[["success"], null], [["waiting", "success"], 5000], [["waiting", "queued"], 2000],
      [["running"], 2000]]) {
      const loading = feed.setFilters({ states });
      asked.at(-1).resolve(page(states.map((status, index) => run(9 - index, status))));
      await loading;
      expect(feed.pause(), states.join()).toBe(pause);
    }
  });

  it("asks for a page that did not come again, and leaves none out", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    let loading = feed.load(true);
    asked[0].resolve(page([run(5), run(4)], 3));
    await loading;
    loading = feed.more();
    asked[1].reject(new Error("down"));
    await loading;
    expect([feed.state.page, feed.state.failed]).toEqual([1, true]);
    loading = feed.more();
    expect(asked[2].page).toBe(2); // it was 3: the runs 3 and 2 were never shown
    asked[2].resolve(page([run(3), run(2)], 3));
    await loading;
    expect([feed.state.items.map((item) => item.id), feed.state.failed]).toEqual([[5, 4, 3, 2], false]);
  });

  it("adds the next page without doubling a run", async () => {
    const { asked, api } = held();
    const feed = createFeed(api);
    let loading = feed.load(true);
    asked[0].resolve(page([run(3), run(2)], 2));
    await loading;
    loading = feed.more();
    asked[1].resolve(page([run(2), run(1)], 2));
    await loading;
    expect([feed.state.items.map((item) => item.id), feed.state.page]).toEqual([[3, 2, 1], 2]);
  });
});
