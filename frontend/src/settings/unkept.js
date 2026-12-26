// SPDX-License-Identifier: AGPL-3.0-or-later
// Texts typed into a step's fields that are no value yet (a JSON with a comma too many). The value there stays what it
// was; the text stays too, in its field and when its window opens again, for as long as the editor is open, its step is
// marked, and nothing is saved or run past it (audit of 24. 12. 2026: a body of forty lines was gone with one mistake).
import { reactive } from "vue";
import { t } from "../texts.js";
import { shown } from "./fields.js";

const texts = reactive(new Map());
const keyOf = (node, field) => JSON.stringify([node.id, field]);
const storedIn = (node, field) => JSON.stringify(node.params?.[field] ?? null);

export function keepText(node, field, text, problem) {
  texts.set(keyOf(node, field), { text, problem, over: storedIn(node, field) });
}

export function dropText(node, field) {
  texts.delete(keyOf(node, field));
}

// {text, problem} of a field, null when it has none or its value was changed since (Undo, a version put back).
export function unkept(node, field) {
  const found = texts.get(keyOf(node, field));
  return found?.over === storedIn(node, field) ? found : null;
}

// The problems such texts make in the steps `nodes`, as the server's check gives its own (saving.byStep): in the fields that
// are shown, as there. `types`: the steps' types by their name.
export function unkeptOf(nodes, types = {}) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return [...texts.keys()].map((key) => JSON.parse(key)).flatMap(([id, field]) => {
    const node = byId.get(id);
    const found = node && unkept(node, field);
    const params = types[node?.type]?.params || [];
    const param = params.find((one) => one.name === field);
    return found && (!param || shown(param, params, node.params)) ? [{ node_id: id, field, message: t(found.problem) }] : [];
  });
}
