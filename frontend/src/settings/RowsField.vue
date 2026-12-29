<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A param of rows (plan 66; the owner, 8. 12.: rows instead of fixed boxes): a row of the step's own columns (a
     text, a text offering the input's names, or a choice), moved up and down, removed, added up to the param's most.
     A case of Switch shows its id: its output, which stays as rows around it come and go. -->
<script setup>
import { computed, nextTick, ref } from "vue";
import { t } from "../texts.js";
import ExprField from "./ExprField.vue";
import OfferedField from "./OfferedField.vue";
import { moveRow, removeRow, setRow } from "./fields.js";
import { addRowOf, canAdd } from "./rows.js";

const props = defineProps({
  param: { type: Object, required: true },
  rows: { type: Array, required: true },
  locked: { type: Boolean, default: false },
  // by a column's name, the names of the input it offers (plan 65), [] when none
  names: { type: Object, default: () => ({}) },
  said: { type: Array, default: null }, // [{text}, …]: what is said under each row (preview.js)
  waiting: { type: Boolean, default: false }, // for a newer one
});
const emit = defineEmits(["change"]);
const root = ref(null);
const full = computed(() => !canAdd(props.param, props.rows));

// A column that names a field of the input as the offered field takes it, also before there is a name to offer.
function offered(column) {
  return { ...column, suggestions: (props.names[column.name] || []).map((name) => ({ value: name, label: name })) };
}
// The focus stays where the person works (review of plans 64-67): on the first of `selectors` that is there and not
// disabled, else on Add a row; a disabled button would send it to the page.
async function keepFocus(selectors) {
  await nextTick();
  const found = [...selectors, "[data-rows-add]"].map((selector) => root.value?.querySelector(selector))
    .find((element) => element && !element.disabled);
  found?.focus();
}
function change(rows, selectors) {
  emit("change", rows);
  if (selectors) keepFocus(selectors);
}
// The row moved by `step` (-1 up, 1 down): the focus goes with it, on the same button, or the other one at an end.
function move(index, step, button) {
  const at = `[data-row-at='${index + step}']`;
  change(moveRow(props.rows, index, step), [`${at} [${button}]`, `${at} [data-row-up]`, `${at} [data-row-down]`]);
}
// A row removed: the focus on the × of the row that took its place, else of the one before.
function remove(index) {
  change(removeRow(props.rows, index), [`[data-row-at='${index}'] [data-row-remove]`,
    `[data-row-at='${index - 1}'] [data-row-remove]`]);
}
// A row added: the focus in its first field.
function add() {
  change(addRowOf(props.param, props.rows), [`[data-row-at='${props.rows.length}'] [data-cell]`]);
}
// A row as a screen reader says it: a case by its id (its output), another by its place.
function numberOf(row, index) {
  return row.id ?? index + 1;
}
</script>

<template>
  <div ref="root" class="settings-rows" :data-rows="param.name">
    <template v-for="(row, index) in rows" :key="row.id ?? index">
    <div class="settings-row" :data-row="row.id ?? index" :data-row-at="index">
      <span v-if="param.ids" class="settings-row-id" :title="t('Output {id}', { id: row.id })">{{ row.id }}</span>
      <template v-for="column in param.columns" :key="column.name">
        <select v-if="column.kind === 'choice'" :aria-label="`${column.label} ${numberOf(row, index)}`"
                :value="row[column.name]" :disabled="locked"
                :data-cell="column.name" @change="change(setRow(rows, index, column.name, $event.target.value))">
          <option v-for="choice in column.choices" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
        </select>
        <OfferedField v-else-if="column.from_input" :id="`row-${param.name}-${index}-${column.name}`"
                      :param="offered(column)" :value="row[column.name] ?? ''" :locked="locked"
                      :aria-label="`${column.label} ${numberOf(row, index)}`" :placeholder="column.label"
                      autocomplete="off" :data-cell="column.name"
                      @change="(value) => change(setRow(rows, index, column.name, value))" />
        <ExprField v-else :aria-label="`${column.label} ${numberOf(row, index)}`" :value="row[column.name] ?? ''"
                   :readonly="locked"
                   :placeholder="column.label" :data-cell="column.name"
                   @change="change(setRow(rows, index, column.name, $event.target.value))" />
      </template>
      <template v-if="!locked">
        <button type="button" class="btn icon ghost" data-row-up :disabled="index === 0"
                :aria-label="t('Move row {number} up', { number: numberOf(row, index) })"
                @click="move(index, -1, 'data-row-up')">↑</button>
        <button type="button" class="btn icon ghost" data-row-down :disabled="index === rows.length - 1"
                :aria-label="t('Move row {number} down', { number: numberOf(row, index) })"
                @click="move(index, 1, 'data-row-down')">↓</button>
        <button type="button" class="btn icon ghost" data-row-remove
                :aria-label="t('Remove row {number}', { number: numberOf(row, index) })"
                @click="remove(index)">×</button>
      </template>
    </div>
    <p v-if="said?.[index]" class="settings-preview settings-row-preview" :class="{ 'is-waiting': waiting }" :data-row-preview="index">{{
      said[index].text }}</p>
    </template>
    <button v-if="!locked" type="button" class="btn small" data-rows-add :disabled="full"
            @click="add">+ {{ t("Add a row") }}</button>
    <p v-if="full && !locked" class="hint">{{ t("At most {count} rows.", { count: param.max }) }}</p>
  </div>
</template>
