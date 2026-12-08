<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A long list of choices (plan 73; the owner, 8. 12.: a dropdown to search and tick, modern): the chosen ones as
     chips, each removable; Choose… opens a panel under them with a search
     and the choices by groups, each group's box ticking all of it. Escape closes the panel, not the step's window,
     and gives the focus back to Choose…; a click outside closes it. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import { t } from "../texts.js";
import { pickerGroups, setChosen } from "./choicesPicker.js";

const props = defineProps({
  param: { type: Object, required: true },
  value: { type: Array, required: true },
  locked: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const open = ref(false);
const query = ref("");
const root = ref(null);
const search = ref(null);
const opener = ref(null);
const groups = computed(() => pickerGroups(props.param, query.value));
const labels = computed(() => new Map((props.param.choices || []).map((choice) => [choice.value, choice.label])));
const chosen = computed(() => new Set(props.value));

function change(values, on) {
  emit("change", setChosen(props.param, props.value, values, on));
}
function ticked(group) {
  const count = group.items.filter((item) => chosen.value.has(item.value)).length;
  return { all: count === group.items.length, some: count > 0 && count < group.items.length };
}
function outside(event) {
  if (!root.value?.contains(event.target)) close(false);
}
async function show() {
  open.value = true;
  document.addEventListener("pointerdown", outside);
  await nextTick();
  search.value?.focus();
}
function close(focusBack = true) {
  open.value = false;
  query.value = "";
  document.removeEventListener("pointerdown", outside);
  if (focusBack) opener.value?.focus();
}
function onEscape(event) {
  if (!open.value) return;  // closed: Escape is the window's
  event.stopPropagation();
  event.preventDefault();
  close();
}
onBeforeUnmount(() => document.removeEventListener("pointerdown", outside));
</script>

<template>
  <!-- Escape anywhere in it while the panel is open (Choose…, a chip's ×) closes only the panel (review of plans 69-73) -->
  <div ref="root" class="picker" :data-picker="param.name" @keydown.esc="onEscape">
    <div class="picker-field">
      <ul class="picker-chips" :aria-label="param.label">
        <li v-for="one in value" :key="one" class="picker-chip" :data-chip="one">{{ labels.get(one) ?? one }}<button
            v-if="!locked" type="button" class="picker-chip-x"
            :aria-label="t('Remove {name}', { name: labels.get(one) ?? one })" @click="change([one], false)">×</button></li>
        <li v-if="!value.length" class="picker-none">{{ t("Nothing chosen.") }}</li>
      </ul>
      <button v-if="!locked" ref="opener" type="button" class="btn small" data-picker-open
              :aria-expanded="open ? 'true' : 'false'" :aria-controls="`picker-${param.name}`"
              @click="open ? close() : show()">{{ t("Choose…") }}</button>
    </div>
    <div v-if="open" :id="`picker-${param.name}`" class="picker-panel" role="group" :aria-label="param.label">
      <input ref="search" v-model="query" type="search" class="picker-search" data-picker-search
             :placeholder="t('Search')" :aria-label="t('Search')" autocomplete="off">
      <div class="picker-list">
        <fieldset v-for="group in groups" :key="group.label" class="picker-group" :data-picker-group="group.label">
          <legend v-if="group.label" class="picker-group-name">
            <label class="check-line"><input type="checkbox" data-picker-all :checked="ticked(group).all"
                   :indeterminate.prop="ticked(group).some" :aria-label="t('All of {group}', { group: group.label })"
                   @change="change(group.items.map((item) => item.value), $event.target.checked)">
              <span aria-hidden="true">{{ group.label }}</span></label>
          </legend>
          <label v-for="item in group.items" :key="item.value" class="check-line picker-item">
            <input type="checkbox" :value="item.value" :checked="chosen.has(item.value)"
                   @change="change([item.value], $event.target.checked)"> <span>{{ item.label }}</span></label>
        </fieldset>
        <p v-if="!groups.length" class="hint">{{ t("Nothing found.") }}</p>
      </div>
      <div class="picker-foot">
        <span class="hint" aria-live="polite">{{ t("Chosen: {count}", { count: value.length }) }}</span>
        <button type="button" class="btn small primary" data-picker-done @click="close()">{{ t("Done") }}</button>
      </div>
    </div>
  </div>
</template>
