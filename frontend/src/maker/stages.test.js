// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 61, Task 6: the maker's stages, which stage a problem of the draft belongs to, the blocks a stage adds, the
// protocols the blocks use and the step's window as the workflow's author will see it.
import { describe, expect, test } from "vitest";
import { STAGES, previewOf, problemsBy, stageOf } from "./stages.js";
import { addBlock, protocolsOf } from "./draft.js";

// The keys a block may have (custom_steps/format.py BLOCK_KEYS): a block the maker adds never has another.
const BLOCK_KEYS = {
  http: ["use", "method", "url", "query", "headers", "body", "sign_in"], script: ["use", "name"], items: ["use", "from"],
  smb: ["use", "operation", "path", "new_path", "content"], ftp: ["use", "operation", "path", "new_path", "content"],
  ssh: ["use", "command"], sql: ["use", "query", "parameters"], email: ["use", "to", "cc", "bcc", "subject", "text", "html"],
  paginate: ["use", "start", "more", "collect", "max"],
};

function draft() {
  return { format: 1, id: "my.step", version: "1.0.0", name: "Mine", allowed: { http: [] }, fields: [], scripts: {},
    operations: [{ name: "run", label: "Run", fields: [], blocks: [] }] };
}

describe("the maker's stages (plan 61)", () => {
  test("five, in the order one thinks about a step", () => {
    expect(STAGES.map((one) => one.key)).toEqual(["what", "fields", "connect", "does", "try"]);
    for (const one of STAGES) expect(one.intro.length).toBeGreaterThan(40);
  });

  test("each problem the server names belongs to a stage", () => {
    for (const part of ["format", "id", "version", "name", "description", "icon", "author", "license", "homepage", "file"]) {
      expect(stageOf(part)).toBe("what");
    }
    expect(stageOf("fields")).toBe("fields");
    expect(stageOf("allowed")).toBe("connect");
    expect(stageOf("credential")).toBe("connect");
    expect(stageOf("operations")).toBe("does");
    expect(stageOf("scripts")).toBe("does");
    expect(stageOf("something new")).toBe("what");
  });

  test("the problems counted by stage", () => {
    expect(problemsBy([{ part: "name" }, { part: "fields" }, { part: "fields" }, { part: "credential" }]))
      .toEqual({ what: 1, fields: 2, connect: 1, does: 0, try: 0 });
  });

  test("a block added of every kind has only the keys the file allows", () => {
    for (const use of Object.keys(BLOCK_KEYS)) {
      const data = draft();
      const block = addBlock(data, data.operations[0], use);
      expect(block.use).toBe(use);
      for (const key of Object.keys(block)) expect(BLOCK_KEYS[use]).toContain(key);
    }
  });

  test("the protocols the blocks use, http first", () => {
    const data = draft();
    expect(protocolsOf(data)).toEqual(["http"]);
    addBlock(data, data.operations[0], "smb");
    addBlock(data, data.operations[0], "email");
    data.allowed = { ftp: ["files.example.com"] };
    expect(protocolsOf(data)).toEqual(["http", "smb", "smtp", "ftp"]);
  });

  test("the window as the author sees it: the operation to choose, each field where it is shown, the sign-in", () => {
    const data = draft();
    data.fields = [{ name: "zone", label: "Zone", kind: "text", hint: "The zone's id" },
      { name: "all", label: "All", kind: "switch" }, { name: "", label: "", kind: "text" }];
    data.operations = [{ name: "list", label: "List", fields: [], blocks: [] },
      { name: "purge", label: "Purge", fields: ["zone", "all"], blocks: [{ use: "http", sign_in: true }] }];
    data.credential = { kind: "bearer" };
    const shown = previewOf(data, "purge");
    expect(shown.operations).toEqual([{ name: "list", label: "List" }, { name: "purge", label: "Purge" }]);
    expect(shown.fields.map((one) => one.name)).toEqual(["zone", "all"]);
    expect(shown.fields[0].hint).toBe("The zone's id");
    expect(shown.signIn).toEqual({ kind: "bearer", required: true });
    expect(previewOf(data, "list").fields).toEqual([]);
  });
});
