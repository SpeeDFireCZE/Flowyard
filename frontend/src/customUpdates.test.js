// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import * as graphs from "./graph.js";
import * as updates from "./customUpdates.js";
import CASES from "./customUpdates.cases.json";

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

  // the versions of one step as the server gives them (tests/test_custom_step_registry.py makes them anew)
  const [OLD, NEW, BARE] = CASES.types;
  const SERVED = Object.fromEntries(CASES.types.map((one) => [one.type, one]));
  const FILLED = { operation: "add", zone: "shop.example.com", record: "TXT", proxied: true, ttl: 60, tags: "a=b", comment: "" };
  function updated(params, to = NEW, types = SERVED) {
    const graph = graphs.createGraph({ nodes: [{ id: "c", name: "DNS", type: OLD.type, type_version: 1, position: [0, 0],
      params, credentials: { auth: 3 }, settings: {} }], edges: [] });
    const lost = updates.update(graph, { type: to.type, nodeIds: ["c"] }, types);
    return { graph, lost, node: graphs.findNode(graph, "c") };
  }

  test("an update carries what the newer version takes, the operation first, says what it does not, and is undone in one", () => {
    const { graph, lost, node } = updated(FILLED);
    expect(node.type).toBe(NEW.type);
    // it became "purge", the first operation: choices come as {value, label}, and no value was ever among them
    expect(node.params).toEqual({ operation: "add", zone: "shop.example.com", record: "A", proxied: true, ttl: 60, tags: [] });
    expect(lost).toEqual(["Record", "Tags"]);  // TXT is no choice any more; tags are pairs; the comment was empty
    expect(node.credentials).toEqual({ auth: 3 });
    graphs.undo(graph);
    expect(graphs.findNode(graph, "c")).toMatchObject({ type: OLD.type, params: FILLED });
  });

  test("an expression goes along in every field that takes one", () => {
    const { lost, node } = updated({ ...FILLED, record: "{{ json.kind }}", ttl: "{{ json.ttl }}", proxied: "{{ json.on }}",
      tags: "{{ json.tags }}", comment: "why" });
    expect(node.params).toMatchObject({ record: "{{ json.kind }}", ttl: "{{ json.ttl }}", proxied: "{{ json.on }}", tags: [] });
    expect(lost).toEqual(["Tags", "Comment"]);
  });

  test("a credential goes along to the same kind of sign-in only: no save took one the step has no place for", () => {
    expect(updated(FILLED, BARE)).toMatchObject({ lost: ["Record", "Tags", "Sign-in"], node: { credentials: {} } });
    const basic = { ...NEW, credentials: [{ ...NEW.credentials[0], types: ["basic"] }] };
    expect(updated(FILLED, NEW, { ...SERVED, [NEW.type]: basic }).node.credentials).toEqual({});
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
    expect(updated({ ...FILLED, proxied: "yes", ttl: "ten", zone: 7 }).node.params)
      .toMatchObject({ proxied: false, ttl: 300, zone: "" });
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
