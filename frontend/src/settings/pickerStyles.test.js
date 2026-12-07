// SPDX-License-Identifier: AGPL-3.0-or-later
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, test } from "vitest";

const here = dirname(fileURLToPath(import.meta.url));
const source = (name) => readFileSync(join(here, name), "utf8");

describe("the list of a picker (found by the simplification of 5. 12.)", () => {
  test("its styles reach every picker that uses its classes, not only the people's", () => {
    // VariablesPicker draws with PeoplePicker's classes: a scoped style would leave its list without a height
    // and its fieldset with the browser's border
    expect(source("VariablesPicker.vue")).toContain('class="settings-people-list"');
    const style = source("PeoplePicker.vue").match(/<style([^>]*)>([\s\S]*?)<\/style>/);
    expect(style[2]).toContain(".settings-people-list");
    expect(style[1]).not.toContain("scoped");
  });
});
