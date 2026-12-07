// SPDX-License-Identifier: AGPL-3.0-or-later
// Steps that miss something (plan 57): what their label says, and the next one the bar shows.
import { describe, expect, test } from "vitest";
import { missingLabels, nextUnfinished, unfinishedOrder } from "./unfinished.js";

const HTTP = { params: [{ name: "url", label: "URL" }, { name: "method", label: "Method" }],
  credentials: [{ name: "auth", label: "Authentication" }] };
const SMB = { params: [{ name: "path", label: "Path" }], credentials: [{ name: "share", label: "Share" }] };

describe("unfinished steps (plan 57)", () => {
  test("the label names the fields and the credentials, each once, in the step's own words", () => {
    const problems = [{ field: "url", message: "Fill this in." }, { field: "url", message: "Fill this in." },
      { field: "share", message: "Choose a credential." }, { field: null, message: "Something else." }];
    expect(missingLabels(problems, HTTP)).toEqual(["URL", "share", "Something else."]);
    expect(missingLabels(problems, SMB)).toEqual(["url", "Share", "Something else."]);
    expect(missingLabels([], SMB)).toEqual([]);
  });

  test("the unfinished steps go in the content's order, and the next one wraps around", () => {
    const nodes = [{ id: "a" }, { id: "b" }, { id: "c" }];
    expect(unfinishedOrder(nodes, { c: [1], a: [1], gone: [1] })).toEqual(["a", "c"]);
    expect(nextUnfinished(["a", "c"], null)).toBe("a");
    expect(nextUnfinished(["a", "c"], "a")).toBe("c");
    expect(nextUnfinished(["a", "c"], "c")).toBe("a");
    expect(nextUnfinished(["a", "c"], "b")).toBe("a");
    expect(nextUnfinished([], "a")).toBe(null);
  });
});
