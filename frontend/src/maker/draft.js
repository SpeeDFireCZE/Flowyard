// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker of custom steps (plan 60): the pure changes of a draft's file (custom_steps/format.py says its shape).
// The maker changes its copy of the file with these, then saves it whole.
import { LongNumber, parseExact } from "../exact.js";

// A field's or a script's name: small letters, digits and _, starting with a letter (custom_steps/format.py).
export const NAME = /^[a-z][a-z0-9_]{0,39}$/;

// `base`_1, `base`_2, ...: the first not in `names`.
export function nextFree(names, base) {
  const taken = new Set(names);
  let number = 1;
  while (taken.has(`${base}_${number}`)) number += 1;
  return `${base}_${number}`;
}

// "field_1" as a label: "Field 1".
function labelOf(name) {
  return name.replace("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

// A field of `kind`, shown by an operation when the step has only one.
export function addField(data, kind) {
  const name = nextFree(data.fields.map((field) => field.name), "field");
  const field = { name, label: labelOf(name), kind };
  if (kind === "choice") {
    field.choices = ["one"];
    field.default = "one";
  }
  data.fields.push(field);
  if (data.operations.length === 1) data.operations[0].fields.push(name);
  return field;
}

// The field at `index` removed, and from the operations that show it (another one of its name, as a pasted file may have,
// stays in them).
export function removeField(data, index) {
  const [{ name }] = data.fields.splice(index, 1);
  if (data.fields.some((field) => field.name === name)) return;
  for (const operation of data.operations) operation.fields = operation.fields.filter((one) => one !== name);
}

// The field at `index` renamed, and in every operation that shows it, unless the name is taken (false).
export function renameField(data, index, to) {
  const from = data.fields[index].name;
  if (from === to) return true;
  if (data.fields.some((field) => field.name === to)) return false;
  data.fields[index].name = to;
  const both = data.fields.some((field) => field.name === from); // it had another one's name: an operation shows both
  for (const operation of data.operations) {
    operation.fields = operation.fields.flatMap((one) => (one !== from ? [one] : both ? [from, to] : [to]));
  }
  return true;
}

// The item at `index` moved by `by` (-1 up, 1 down) within the list; at an end it stays.
export function moveItem(list, index, by) {
  const to = index + by;
  if (to < 0 || to >= list.length) return;
  const [item] = list.splice(index, 1);
  list.splice(to, 0, item);
}

export function addScript(data) {
  const name = nextFree(Object.keys(data.scripts), "script");
  data.scripts = { ...data.scripts, [name]: "return answer;" };
  return name;
}

// A script renamed, and the blocks that run it, unless the name is taken (false).
export function renameScript(data, from, to) {
  if (from === to) return true;
  if (!(from in data.scripts) || to in data.scripts) return false;
  data.scripts = Object.fromEntries(Object.entries(data.scripts).map(([name, code]) => [name === from ? to : name, code]));
  for (const operation of data.operations) {
    for (const block of operation.blocks) if (block.use === "script" && block.name === from) block.name = to;
  }
  return true;
}

const ANSWER = "{{ answer }}";
// A new block of each kind, as a person starts from it (plan 61): what it needs first, filled with a sensible start.
const NEW_BLOCKS = {
  http: () => ({ use: "http", method: "GET", url: "https://", sign_in: false }),
  items: () => ({ use: "items", from: "{{ answer.body }}" }),
  smb: () => ({ use: "smb", operation: "list", path: "" }),
  ftp: () => ({ use: "ftp", operation: "list", path: "/" }),
  ssh: () => ({ use: "ssh", command: "" }),
  sql: () => ({ use: "sql", query: "select 1" }),
  email: () => ({ use: "email", to: "", subject: "", text: "" }),
  paginate: () => ({ use: "paginate", start: 1, more: "{{ answer.body.next }}", collect: ANSWER, max: 10 }),
};

// A block of `use` at the end of `operation`; a script block gets a new script.
export function addBlock(data, operation, use) {
  const block = use === "script" ? { use, name: addScript(data) } : NEW_BLOCKS[use]();
  operation.blocks.push(block);
  return block;
}

// The protocol of each block that connects by another than HTTP, always with the step's credential
// (custom_steps/format.py BLOCK_PROTOCOL)
export const BLOCK_PROTOCOL = { smb: "smb", ftp: "ftp", ssh: "ssh", sql: "sql", email: "smtp" };

export const blocksOf = (data) => data.operations.flatMap((operation) => operation.blocks);

// The protocols the step's blocks use, http first, then those it lists hosts for already.
export function protocolsOf(data) {
  return [...new Set(["http", ...blocksOf(data).map((block) => BLOCK_PROTOCOL[block.use]).filter(Boolean),
    ...Object.keys(data.allowed)])];
}

export function addOperation(data) {
  const name = nextFree(data.operations.map((one) => one.name), "operation");
  data.operations.push({ name, label: labelOf(name), fields: [], blocks: [] });
}

// An operation removed; the step keeps one at least.
export function removeOperation(data, index) {
  if (data.operations.length > 1) data.operations.splice(index, 1);
}

// The hosts typed in a text: split by commas, spaces or lines, in small letters, each once.
export function hostsOf(text) {
  const found = [];
  for (const one of String(text || "").toLowerCase().split(/[\s,]+/)) if (one && !found.includes(one)) found.push(one);
  return found;
}

// A block's or a field's key for the list that shows it (review of plan 60, I2): it goes with the item when that moves.
const KEYS = new WeakMap();
let lastKey = 0;
export function itemKey(item) {
  if (!KEYS.has(item)) {
    lastKey += 1;
    KEYS.set(item, lastKey);
  }
  return KEYS.get(item);
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value) && !(value instanceof LongNumber);
const listed = (value) => (Array.isArray(value) ? value : [value]).flatMap((one) => (isObject(one) || one == null ? []
  : String(one).split(/[\n,]/))).map((one) => one.trim()).filter(Boolean);

// Pairs written as an object, the way most write headers.
const pairsOf = (value) => (isObject(value) ? Object.entries(value).map(([name, one]) => ({ name, value: one }))
  : (Array.isArray(value) ? value : []).filter(isObject))
  .map((one) => ({ name: String(one.name ?? ""), value: typeof one.value === "string" ? one.value : JSON.stringify(one.value ?? "") }));

// The object or the list a text stands for (a JSON default as it was typed), else the value as it is.
function meant(value) {
  return typeof value === "string" && /^\s*[[{]/.test(value) ? meantBy(value) : value;
}

// What a text typed for a value stands for: the value of its JSON, else the text as it is; undefined for an empty one.
export function meantBy(text) {
  if (!text.trim()) return undefined;
  try {
    return parseExact(text);
  } catch {
    return text;
  }
}

// A draft made ready for the maker (plan 61: a file an AI wrote may leave out what is optional, or hold it in another
// shape): fields and the operations' fields and blocks lists, scripts an object, one operation at least; choices and
// hosts written as a text or a list, pairs as an object, a JSON default as its text in the shape the file has. What has
// the right shape stays as it is; what the maker cannot edit (a field, an operation or a block that is no object, a
// script that is no text) goes, and its part is said in `left`.
export function shaped(data, left = []) {
  const found = isObject(data) ? data : {};
  const kept = (list, fine, part) => {
    const all = Array.isArray(list) ? list : [];
    const right = all.filter(fine);
    if (right.length < all.length) left.push(part);
    return right;
  };
  found.fields = kept(found.fields, isObject, "fields");
  for (const field of found.fields) {
    if (field.kind === "choice" || "choices" in field) field.choices = listed(field.choices);
    if (field.kind === "json" && "default" in field) field.default = meant(field.default);
  }
  const scripts = isObject(found.scripts) ? Object.entries(found.scripts) : [];
  found.scripts = Object.fromEntries(kept(scripts, ([, code]) => typeof code === "string", "scripts"));
  if (typeof found.credential === "string") found.credential = { kind: found.credential };
  const allowed = isObject(found.allowed) ? found.allowed : { http: found.allowed };
  found.allowed = Object.fromEntries(Object.entries("http" in allowed ? allowed : { http: [], ...allowed })
    .map(([protocol, hosts]) => [protocol, hostsOf(listed(hosts).join("\n"))]));
  const operations = kept(found.operations, isObject, "operations");
  for (const operation of operations) {
    operation.fields = listed(operation.fields);
    operation.blocks = kept(operation.blocks, isObject, "blocks");
    for (const block of operation.blocks) {
      for (const key of ["query", "headers"]) if (key in block) block[key] = pairsOf(block[key]);
    }
  }
  found.operations = operations.length ? operations : [{ name: "run", label: "Run", fields: [], blocks: [] }];
  return found;
}
