<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The rows of a name and a value (Set fields, headers…): typed here, or put together by clicking in a window over this one (plan 91), and
     under each what it gives for the first item. -->
<script setup>
import { t } from "../texts.js";
import Icon from "../canvas/Icon.vue";
import { BUILD } from "../canvas/icons.js";
import ExprField from "./ExprField.vue";
import { addRow, setRow } from "./fields.js";
import OfferedField from "./OfferedField.vue";
import { isOlder } from "./preview.js";
import { vStored } from "./stored.js";

const props = defineProps({
  param: { type: Object, required: true },
  rows: { type: Array, required: true },
  locked: { type: Boolean, default: false },
  built: { type: Boolean, default: false }, // whether they have the window
  said: { type: Object, default: null }, // {a row's place: {text} or {error}}: what is said under it (preview.js)
  offered: { type: Object, default: null }, // the param with the fields of the input to pick a name from (SettingsWindow)
});
const emit = defineEmits(["change", "remove", "build"]);
const put = (index, key, value) => emit("change", setRow(props.rows, index, key, value));
</script>

<template>
  <span class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></span>
  <template v-for="(row, index) in rows" :key="index">
    <div class="settings-row">
      <OfferedField v-if="offered" :id="`row-${param.name}-${index}-name`" :param="offered" :value="row.name" :locked="locked" autocomplete="off"
                    :aria-label="`${t('Name')} ${index + 1}`" :placeholder="t('Name')" @change="(value) => put(index, 'name', value)" />
      <input v-else v-stored="row.name" :aria-label="`${t('Name')} ${index + 1}`" :readonly="locked" :placeholder="t('Name')"
             :data-takes-names="param.names_fields ? '' : null" @change="(event) => put(index, 'name', event.target.value)">
      <ExprField :aria-label="`${t('Value')} ${index + 1}`" :value="row.value" :readonly="locked" :placeholder="t('Value')"
                 @change="(event) => put(index, 'value', event.target.value)" />
      <button v-if="built" type="button" class="btn icon ghost" data-build-row :title="t('Build by clicking')" aria-haspopup="dialog"
              :aria-label="t('Build the value {number} by clicking', { number: index + 1 })" @click="emit('build', index)"><Icon :path="BUILD" /></button>
      <button v-if="!locked" type="button" class="btn icon ghost" data-remove-row :aria-label="t('Remove row {number}', { number: index + 1 })"
              @click="emit('remove', index)">×</button>
    </div>
    <p v-if="said?.[index]" class="settings-preview settings-row-preview" :class="{ 'is-waiting': isOlder(said[index], row.value) }"
       :data-row-preview="index">
      <span v-if="said[index].error" class="settings-problem">{{ said[index].error }}</span>
      <template v-else>{{ t("Result: {value}", { value: said[index].text }) }}</template></p>
  </template>
  <div v-if="!locked" class="settings-buttons">
    <button v-if="built" type="button" class="btn small" data-build-new aria-haspopup="dialog" @click="emit('build', rows.length)">
      <Icon :path="BUILD" :size="16" /> {{ t("Build a value") }}</button>
    <button type="button" class="btn small" data-add-row @click="emit('change', addRow(rows))">+ {{ t("Add a row") }}</button>
  </div>
</template>
