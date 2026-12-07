// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import * as graphs from "./graph.js";
import * as updates from "./customUpdates.js";

function type(version, params = ["zone"]) {
  return { type: `custom:community.cloudflare@${version}`, label: "Cloudflare", group: "action", inputs: ["main"],
    outputs: ["main"], params: params.map((name) => ({ name, default: "" })),
    custom: { id: "community.cloudflare", version } };
}

const TYPES = {
  manualTrigger: { type: "manualTrigger", group: "trigger", inputs: [], outputs: ["main"], params: [] },
  "custom:community.cloudflare@1.9.0": type("1.9.0"),
  "custom:community.cloudflare@1.10.0": type("1.10.0", ["zone", "purge_all"]),
  "custom:other.step@2.0.0": { ...type("2.0.0"), type: "custom:other.step@2.0.0", custom: { id: "other.step", version: "2.0.0" } },
};

function flow() {
  return graphs.createGraph({ nodes: [
    { id: "m", name: "Start", type: "manualTrigger", type_version: 1, position: [0, 0], params: {}, credentials: {}, settings: {} },
    { id: "c", name: "Cf", type: "custom:community.cloudflare@1.9.0", type_version: 1, position: [200, 0],
      params: { zone: "z1", gone: "x" }, credentials: { auth: 3 }, settings: {} }],
  edges: [{ from: "m", output: "main", to: "c", input: "main" }] });
}

describe("a newer version of a custom step offered in the editor (plan 60)", () => {
  test("the newest of the same id, by numbers", () => {
    expect(updates.newerOf("custom:community.cloudflare@1.9.0", TYPES)).toBe("custom:community.cloudflare@1.10.0");
    expect(updates.newerOf("custom:community.cloudflare@1.10.0", TYPES)).toBe(null);
    expect(updates.newerOf("custom:other.step@2.0.0", TYPES)).toBe(null);
    expect(updates.newerOf("manualTrigger", TYPES)).toBe(null);
  });

  test("offers name what may be updated, and nothing without custom steps", () => {
    expect(updates.offers(flow(), TYPES)).toEqual([{ from: "1.9.0", to: "1.10.0", name: "Cloudflare",
      type: "custom:community.cloudflare@1.10.0", nodeIds: ["c"] }]);
    const plain = graphs.createGraph({ nodes: [], edges: [] });
    expect(updates.offers(plain, TYPES)).toEqual([]);
  });

  test("an update carries the fields by name, drops the others, and one Undo takes it back", () => {
    const graph = flow();
    const [offer] = updates.offers(graph, TYPES);
    const done = updates.update(graph, offer, TYPES);
    const node = graphs.findNode(graph, "c");
    expect(done).toEqual({ nodeIds: ["c"], dropped: ["gone"] });
    expect(node.type).toBe("custom:community.cloudflare@1.10.0");
    expect(node.params).toEqual({ zone: "z1", purge_all: "" });
    expect(node.credentials).toEqual({ auth: 3 });
    graphs.undo(graph);
    expect(graphs.findNode(graph, "c").type).toBe("custom:community.cloudflare@1.9.0");
  });

  test("Not now hides an offer for that version of that workflow in this browser", () => {
    const kept = new Map();
    const storage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value) };
    expect(updates.hidden(7, "custom:community.cloudflare@1.10.0", storage)).toBe(false);
    updates.hide(7, "custom:community.cloudflare@1.10.0", storage);
    expect(updates.hidden(7, "custom:community.cloudflare@1.10.0", storage)).toBe(true);
    expect(updates.hidden(8, "custom:community.cloudflare@1.10.0", storage)).toBe(false);
  });

  test("Steps offers each custom step in its newest version only", () => {
    expect(updates.newestOnly(Object.values(TYPES)).map((one) => one.type)).toEqual(
      ["manualTrigger", "custom:community.cloudflare@1.10.0", "custom:other.step@2.0.0"]);
  });

  test("a value the newer version cannot take starts from its default (review of plan 60, M8)", () => {
    const types = { ...TYPES, "custom:community.cloudflare@1.10.0": { ...type("1.10.0"),
      params: [{ name: "zone", kind: "choice", choices: ["a", "b"], default: "a" },
        { name: "count", kind: "number", default: 1 }, { name: "on", kind: "switch", default: false }] } };
    const graph = flow();
    graphs.findNode(graph, "c").params = { zone: "z1", count: "ten", on: "yes" };
    const [offer] = updates.offers(graph, types);
    updates.update(graph, offer, types);
    expect(graphs.findNode(graph, "c").params).toEqual({ zone: "a", count: 1, on: false });
    graphs.findNode(graph, "c").params = { zone: "b", count: "{{ $json.n }}", on: true };
    expect(updates.carried({ name: "count", kind: "number", default: 1 }, "{{ $json.n }}")).toBe("{{ $json.n }}");
  });

  test("the steps updated stay marked only while they are on the newer version", () => {
    const graph = flow();
    const [offer] = updates.offers(graph, TYPES);
    updates.update(graph, offer, TYPES);
    const marks = { c: offer.type };
    expect(updates.stillUpdated(graph, marks)).toEqual({ c: "updated" });
    graphs.undo(graph);
    expect(updates.stillUpdated(graph, marks)).toEqual({});
  });
});
