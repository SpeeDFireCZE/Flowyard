// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker of custom steps (plan 60): the pure changes of a draft's file (custom_steps/format.py says its shape).
// The maker changes its copy of the file with these, then saves it whole.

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

export function removeField(data, name) {
  data.fields = data.fields.filter((field) => field.name !== name);
  for (const operation of data.operations) operation.fields = operation.fields.filter((one) => one !== name);
}

// A field renamed in every operation that shows it, unless the name is taken (false).
export function renameField(data, from, to) {
  if (from === to) return true;
  if (data.fields.some((field) => field.name === to)) return false;
  const field = data.fields.find((one) => one.name === from);
  if (!field) return false;
  field.name = to;
  for (const operation of data.operations) operation.fields = operation.fields.map((one) => (one === from ? to : one));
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
  const name = nextFree(Object.keys(data.scripts || {}), "script");
  data.scripts = { ...(data.scripts || {}), [name]: "return answer;" };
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
  const block = use === "script" ? { use, name: addScript(data) } : (NEW_BLOCKS[use] || NEW_BLOCKS.items)();
  operation.blocks.push(block);
  return block;
}

// The protocol of each block that connects (custom_steps/format.py BLOCK_PROTOCOL)
export const BLOCK_PROTOCOL = { http: "http", smb: "smb", ftp: "ftp", ssh: "ssh", sql: "sql", email: "smtp" };

// The protocols the step's blocks use, http first, then those it lists hosts for already.
export function protocolsOf(data) {
  const found = ["http"];
  for (const operation of data.operations || []) {
    for (const block of operation?.blocks || []) {
      const protocol = BLOCK_PROTOCOL[block?.use];
      if (protocol && !found.includes(protocol)) found.push(protocol);
    }
  }
  for (const protocol of Object.keys(data.allowed || {})) if (!found.includes(protocol)) found.push(protocol);
  return found;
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

// A block's key for the list that shows it (review of plan 60, I2): it goes with the block when the block moves.
const KEYS = new WeakMap();
let lastKey = 0;
export function blockKey(block) {
  if (!KEYS.has(block)) {
    lastKey += 1;
    KEYS.set(block, lastKey);
  }
  return KEYS.get(block);
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

// A draft made ready for the maker (plan 61: a file an AI wrote may leave out what is optional, or hold it in another
// shape): fields and the operations' fields and blocks lists, scripts an object, one operation at least. What has
// the right shape stays as it is; what the maker cannot edit (a field, an operation or a block that is no object)
// goes.
export function shaped(data, left = []) {
  const found = isObject(data) ? data : {};
  // the objects of a list kept; the name of the list said in `left` when one was not
  const objects = (list, what) => {
    const kept = (Array.isArray(list) ? list : []).filter(isObject);
    if (Array.isArray(list) && kept.length < list.length) left.push(what);
    return kept;
  };
  found.fields = objects(found.fields, "fields");
  if (!isObject(found.scripts)) found.scripts = {};
  const operations = objects(found.operations, "operations");
  for (const operation of operations) {
    if (!Array.isArray(operation.fields)) operation.fields = [];
    operation.blocks = objects(operation.blocks, "blocks");
  }
  found.operations = operations.length ? operations : [{ name: "run", label: "Run", fields: [], blocks: [] }];
  return found;
}
