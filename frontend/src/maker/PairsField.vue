<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Pairs of a name and a value in the maker: an HTTP block's query and headers, a field of pairs in Try. -->
<script setup>
import { addRow, removeRow, setRow } from "../settings/fields.js";
import { t } from "../texts.js";

const props = defineProps({
  pairs: { type: Array, required: true }, // [{name, value}]
  legend: { type: String, required: true },
  add: { type: String, required: true }, // the words of the button that adds one
});
const emit = defineEmits(["change"]);
const set = (index, key, value) => emit("change", setRow(props.pairs, index, key, value));
</script>

<template>
  <fieldset class="maker-pairs">
    <legend>{{ legend }}</legend>
    <div v-for="(pair, index) in pairs" :key="index" class="settings-row">
      <input class="code" :value="pair.name" :aria-label="`${t('Name')} ${index + 1}`" :placeholder="t('Name')" spellcheck="false"
             @input="set(index, 'name', $event.target.value)">
      <input class="code" :value="pair.value" :aria-label="`${t('Value')} ${index + 1}`" :placeholder="t('Value')"
             spellcheck="false" @input="set(index, 'value', $event.target.value)">
      <button type="button" class="btn small ghost" :aria-label="t('Remove row {number}', { number: index + 1 })"
              @click="emit('change', removeRow(pairs, index))">✕</button>
    </div>
    <button type="button" class="btn small" @click="emit('change', addRow({ kind: 'pairs' }, pairs))">{{ add }}</button>
  </fieldset>
</template>
