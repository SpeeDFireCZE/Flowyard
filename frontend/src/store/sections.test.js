// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 69 (the owner, 8. 12.): the store opens folded, a section for each service, a search opens what matches.
// Plan 72 (the owner, 8. 12.): Flowyard's own steps in one section, under the headings of their four groups.
import { expect, test } from "vitest";
import { isTrigger, storeSections } from "./sections.js";

// each section's order and label, as the server describes them (flowyard/nodes/sections.py)
const SECTIONS = { trigger: [0, "Triggers"], action: [1, "Actions"], logic: [2, "Logic"], data: [3, "Data"],
  discord: [6, "Discord"], custom: [12, "Custom steps"] };
function type(name, group, section = group, description = "") {
  const [order, label] = SECTIONS[section];
  return { type: name, label: name, description, group, section, section_label: label, section_order: order };
}
const TYPES = [type("manualTrigger", "trigger"), type("set", "data"), type("discordTrigger", "trigger", "discord"),
  type("discordSend", "action", "discord", "Sends a message to a channel"), type("if", "logic"),
  type("packageInput", "logic"), type("custom:x@1", "action", "custom")];
const keys = (found) => found.map((one) => [one.key, one.open, one.steps.map((step) => step.type)]);
const parts = (section) => section.parts.map((part) => [part.key, part.label, part.steps.map((step) => step.type)]);

test("folded by default, open where asked: Flowyard first, the services, the custom steps", () => {
  const found = storeSections(TYPES, "", new Set(["discord"]));
  expect(keys(found)).toEqual([["flowyard", false, ["manualTrigger", "if", "set"]],
    ["discord", true, ["discordTrigger", "discordSend"]], ["custom", false, ["custom:x@1"]]]);
  expect(found.map((one) => [one.label, one.family, one.count, Boolean(one.caption)])).toEqual([
    ["Flowyard", "flowyard", 3, false], ["Discord", "service", 2, true], ["Custom steps", "custom", 1, false]]);
});

test("Flowyard's steps are under the headings of their groups, in the server's order", () => {
  expect(parts(storeSections(TYPES, "", new Set())[0])).toEqual([
    ["trigger", "Triggers", ["manualTrigger"]], ["logic", "Logic", ["if"]], ["data", "Data", ["set"]]]);
});

test("a search shows only matching steps, their sections open", () => {
  expect(keys(storeSections(TYPES, "disc", new Set()))).toEqual([["discord", true, ["discordTrigger", "discordSend"]]]);
  // the description counts too
  expect(keys(storeSections(TYPES, "CHANNEL", new Set()))).toEqual([["discord", true, ["discordSend"]]]);
});

test("a search matching one Data step opens Flowyard with only that heading", () => {  // Review Focus 1
  const [flowyard] = storeSections(TYPES, "set", new Set());
  expect([flowyard.key, flowyard.open, parts(flowyard)]).toEqual(["flowyard", true, [["data", "Data", ["set"]]]]);
});

test("a search with nothing found gives no section", () => {
  expect(storeSections(TYPES, "nothing like it", new Set())).toEqual([]);
});

test("clearing the search gives back the folds that were open", () => {  // Review Focus 5
  const open = new Set(["flowyard"]);
  storeSections(TYPES, "disc", open);
  const opened = keys(storeSections(TYPES, "  ", open)).filter(([, isOpen]) => isOpen).map(([key]) => key);
  expect(opened).toEqual(["flowyard"]);
});

test("a section the editor does not know falls back to the step's group, under Flowyard", () => {  // Review Focus 3
  const odd = { ...type("odd", "logic"), section: "nowhere", section_label: undefined, section_order: undefined };
  const [flowyard] = storeSections([...TYPES, odd], "", new Set());
  expect(parts(flowyard).find(([key]) => key === "logic")[2]).toEqual(["if", "odd"]);
});

test("a section a newer server names is a service of its own", () => {  // Review Focus 2
  const newer = { ...type("zulipSend", "action"), section: "zulip", section_label: "Zulip", section_order: 9 };
  const found = storeSections([...TYPES, newer], "", new Set());
  expect(found.map((one) => [one.key, one.family])).toEqual([["flowyard", "flowyard"], ["discord", "service"],
    ["zulip", "service"], ["custom", "custom"]]);
});

test("a service's trigger is in its section, not under Flowyard's Triggers, and is marked a trigger", () => {
  const [flowyard] = storeSections(TYPES, "", new Set());
  expect(flowyard.parts[0].steps.map((step) => step.type)).toEqual(["manualTrigger"]);
  expect([isTrigger(TYPES[2]), isTrigger(TYPES[3])]).toEqual([true, false]);
});

test("a heading folds its section during a search too; a new search opens all again (review of plans 69-73)", () => {
  const folded = new Set(["discord"]);
  expect(keys(storeSections(TYPES, "disc", new Set(), folded))).toEqual([["discord", false, ["discordTrigger", "discordSend"]]]);
  expect(storeSections(TYPES, "disc", new Set(), new Set())[0].open).toBe(true);
  expect(storeSections(TYPES, "", new Set(["discord"]), new Set(["discord"])).find((one) => one.key === "discord").open)
    .toBe(true);  // without a search the folds opened by hand decide
});
