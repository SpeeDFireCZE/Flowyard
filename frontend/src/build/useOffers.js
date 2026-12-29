// SPDX-License-Identifier: AGPL-3.0-or-later
// What a value may be made from, as the window offers it (plan 91): the steps before this one, the fields of the source that is chosen (a
// step's data come once it is), and those that may stand beside a number or a text.
import { computed, ref, watch } from "vue";
import { asOffers, fieldsOf, sideOffers } from "./sources.js";

// `props`: the window's; `parts`: its values (parts.js), `line`: the one that is open (lines.js).
export function useOffers(props, parts, line) {
  const loaded = ref({}); // name -> {fields, reader} of the steps looked into, null when their data did not come
  const variables = ref([]);
  const stepNames = computed(() => {
    const names = [...props.steps.map((one) => one.name), ...parts.value.values.map((one) => one.step)]; // "": of no step
    return [...new Set(names.filter(Boolean))];
  });
  watch([() => line.value.step, () => props.steps], async ([wanted]) => { // the steps: a run ended meanwhile
    const one = props.steps.find(({ name }) => name === wanted);
    if (!one) return;
    const found = await props.itemsOf(one.id).catch(() => null);
    loaded.value = { ...loaded.value, [wanted]: found && { fields: fieldsOf(found.items), reader: found.reader } };
  }, { immediate: true });
  props.variables().then((names) => { variables.value = names; }, () => {}); // for another field beside a number too
  // The fields to choose from; null where there is none to choose
  const offered = computed(() => {
    switch (line.value.from) {
      case "input": return fieldsOf(props.items);
      case "step": return loaded.value[line.value.step]?.fields || [];
      case "variable": return asOffers(variables.value);
      case "other": return sideOffers(props.items);
      default: return null;
    }
  });
  const beside = computed(() => [...fieldsOf(props.items, true), ...asOffers(variables.value.map((one) => `vars.${one}`))]);
  return { stepNames, loaded, offered, beside };
}
