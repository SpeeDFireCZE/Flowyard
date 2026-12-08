// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 73 (the owner, 8. 12.): a long list of choices is picked from a panel with a search, by groups.
import { expect, test } from "vitest";
import { pickerGroups, setChosen, usesPicker } from "./choicesPicker.js";

const choice = (value, label) => ({ value, label });
const EVENTS = {
  name: "events", kind: "choices",
  choices: [choice("ic", "Issue created"), choice("iu", "Issue updated"), choice("cc", "Comment created"),
    choice("cd", "Comment deleted"), choice("sc", "Sprint created")],
  choice_groups: [{ label: "Issues", values: ["ic", "iu"] }, { label: "Comments", values: ["cc", "cd"] },
    { label: "Sprints", values: ["sc"] }],
};
const labels = (groups) => groups.map((group) => [group.label, group.items.map((item) => item.value)]);

test("long lists and grouped ones use the picker; a few choices stay checkboxes", () => {
  const days = { kind: "choices", choices: "mon tue wed thu fri sat sun".split(" ").map((d) => choice(d, d)) };
  expect([usesPicker(EVENTS), usesPicker(days)]).toEqual([true, false]);
  expect(usesPicker({ kind: "choices", choices: Array.from({ length: 9 }, (_, i) => choice(`v${i}`, `V${i}`)) }))
    .toBe(true);
  expect(usesPicker({ kind: "text" })).toBe(false);
});

test("the groups in their order; without a search all of them", () => {
  expect(labels(pickerGroups(EVENTS, ""))).toEqual([["Issues", ["ic", "iu"]], ["Comments", ["cc", "cd"]],
    ["Sprints", ["sc"]]]);
});

test("a search keeps the matching choices, a group's name its whole group, nothing no group", () => {  // RF 1
  expect(labels(pickerGroups(EVENTS, "created"))).toEqual([["Issues", ["ic"]], ["Comments", ["cc"]],
    ["Sprints", ["sc"]]]);
  expect(labels(pickerGroups(EVENTS, "COMMENTS"))).toEqual([["Comments", ["cc", "cd"]]]);
  expect(pickerGroups(EVENTS, "nothing like it")).toEqual([]);
});

test("choices without groups are one group without a name; those in none go last", () => {
  const plain = { kind: "choices", choices: EVENTS.choices };
  expect(labels(pickerGroups(plain, ""))).toEqual([["", ["ic", "iu", "cc", "cd", "sc"]]]);
  const partly = { ...EVENTS, choice_groups: [{ label: "Issues", values: ["ic", "iu"] }] };
  expect(labels(pickerGroups(partly, ""))).toEqual([["Issues", ["ic", "iu"]], ["", ["cc", "cd", "sc"]]]);
});

test("ticking keeps the choices' order; a whole group at once", () => {  // RF 2
  expect(setChosen(EVENTS, ["sc"], ["ic"], true)).toEqual(["ic", "sc"]);
  expect(setChosen(EVENTS, ["iu"], ["ic", "iu"], true)).toEqual(["ic", "iu"]);
  expect(setChosen(EVENTS, ["ic", "iu", "sc"], ["ic", "iu"], false)).toEqual(["sc"]);
});

test("a value no longer a choice stays kept, after the known ones", () => {  // RF 5
  expect(setChosen(EVENTS, ["gone", "cc"], ["ic"], true)).toEqual(["ic", "cc", "gone"]);
});
