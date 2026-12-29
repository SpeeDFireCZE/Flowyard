// SPDX-License-Identifier: AGPL-3.0-or-later
// The window a value is built in, as the window of a step opens it (plan 91): for which row, and what it asks of the step: the steps before
// it with what they gave, and the project's variables.
import { computed, ref } from "vue";
import { api, runs } from "../api.js";
import { focusBack } from "../focusBack.js";
import { earlierChoices, pinnedRecord, readByName, stepsLeadingTo } from "../run/inputBefore.js";

// `props` of the step's window; `names`: of the steps by their ids; `readerOf`: settings/preview.js; `focusOn(what was built)`: where the button
// that opened the window is gone, or is of another condition: this one went to another group.
export function useBuilding(props, { names, readerOf, focusOn }) {
  // {param, index, group}: the row, one past the last for a new one, and the group of a condition; `landed`: where that one stands then,
  // `isMoved`: another place than it had
  const building = ref(null);
  focusBack(building, focusOn, ({ isMoved }) => isMoved);
  const stepsBefore = computed(() => {
    const leading = stepsLeadingTo(props.edges, props.node.id, props.steps);
    const gave = (one) => leading.includes(one.node_id) && one.status === "success" && !props.pins[one.node_id];
    const pinned = leading.filter((id) => props.pins[id]).map((id) => ({ id, name: names.value[id] }));
    return [...earlierChoices(props.run?.steps || [], gave, names.value), ...pinned];
  });
  async function itemsOf(id) {
    const type = props.steps.find((one) => one.id === id)?.type;
    const record = props.pins[id] ? { ...pinnedRecord(props.pins[id]), outputs_shown: {}, node_type: type }
      : await runs.step(props.run.id, id);
    return { items: readByName(record).items, reader: await readerOf(names.value[id]) };
  }
  const variables = async () => (await api.variables(props.workflow)).choices.map((one) => one.name);
  return { building, stepsBefore, itemsOf, variables };
}
