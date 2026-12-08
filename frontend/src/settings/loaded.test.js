// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 67: a field's choices loaded from the service, kept while the window is open for the same credential and the
// same values of the fields it needs; dropped (asked anew) when any of them changes.
import { expect, test } from "vitest";
import { loadKey, missingFor, slotOf } from "./loaded.js";

const TYPE = { credentials: [{ name: "edgegrid", types: ["akamai"] }],
  params: [{ name: "contract_id", label: "Contract ID" }, { name: "group_id", label: "Group ID",
    load: { needs: ["contract_id"] } }] };
const GROUP = TYPE.params[1];

test("the key: the field, the credential and the values it needs", () => {
  const node = { credentials: { edgegrid: 4 }, params: { contract_id: "ctr_1" } };
  expect(loadKey(GROUP, node, TYPE)).toBe(loadKey(GROUP, { ...node }, TYPE));
  expect(loadKey(GROUP, node, TYPE)).not.toBe(loadKey(GROUP, { ...node, credentials: { edgegrid: 5 } }, TYPE));
  expect(loadKey(GROUP, node, TYPE)).not.toBe(loadKey(GROUP, { ...node, params: { contract_id: "ctr_2" } }, TYPE));
});

test("what is missing before it can load: the credential, then a field it needs", () => {
  expect(slotOf(TYPE)).toBe("edgegrid");
  expect(missingFor(GROUP, { credentials: {}, params: {} }, TYPE)).toEqual({ what: "credential" });
  expect(missingFor(GROUP, { credentials: { edgegrid: 4 }, params: {} }, TYPE)).toEqual({ what: "field",
    field: "Contract ID" });
  expect(missingFor(GROUP, { credentials: { edgegrid: 4 }, params: { contract_id: "ctr_1" } }, TYPE)).toBeNull();
});
