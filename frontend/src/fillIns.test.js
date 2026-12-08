// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 64: a step's "Fill in for" sets several fields at once; one Undo takes them all back.
import { expect, test } from "vitest";
import { addNode, createGraph, findNode, setParams, undo } from "./graph.js";

const WEBHOOK = { type: "webhookTrigger", label: "Webhook", inputs: [], outputs: ["main"],
  params: [{ name: "signature_header", default: "X-Signature" }, { name: "signature_prefix", default: "" }] };
const GITHUB = { signature_header: "X-Hub-Signature-256", signature_prefix: "sha256=" };

test("several params at once, one Undo for all of them", () => {
  const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
  const hook = addNode(graph, WEBHOOK, { x: 0, y: 0 });
  const before = { ...findNode(graph, hook.id).params };
  expect(setParams(graph, hook.id, GITHUB)).toBe(true);
  expect(findNode(graph, hook.id).params).toMatchObject(GITHUB);
  undo(graph);
  expect(findNode(graph, hook.id).params).toEqual(before);
});

test("nothing changed: false, and no step of Undo", () => {
  const graph = createGraph({ engine_version: 1, nodes: [], edges: [], settings: {} });
  const hook = addNode(graph, WEBHOOK, { x: 0, y: 0 });
  setParams(graph, hook.id, GITHUB);
  expect(setParams(graph, hook.id, GITHUB)).toBe(false);
  undo(graph);
  expect(findNode(graph, hook.id).params.signature_prefix).not.toBe("sha256=");
});
