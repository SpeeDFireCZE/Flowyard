<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The fields of the data the step AI answers (plan 32): a name, a type and what it means, in order; each change a
     new list for the window to commit. -->
<script setup>
import { t } from "../texts.js";
import { DATA_TYPES, addDataField, setDataField } from "./dataFields.js";
import { moveField, removeField } from "./formFields.js";

const props = defineProps({
  label: { type: String, required: true },
  fields: { type: Array, default: () => [] },
  locked: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const TYPE_LABELS = { text: "Text", number: "Number", yes_no: "Yes or no", list: "List of texts" };
const change = (fields) => emit("change", fields);
</script>

<template>
  <fieldset class="settings-form-fields" data-data-fields>
    <legend class="field-label">{{ label }}</legend>
    <p v-if="!fields.length" class="hint">{{ t("No field yet.") }}</p>
    <div v-for="(field, index) in fields" :key="index" class="settings-form-field" :data-data-field="index">
      <span class="settings-form-field-line">
        <input :aria-label="t('Name in the data')" :placeholder="t('Name in the data')" :value="field.name"
               :readonly="locked" class="code" spellcheck="false"
               @change="change(setDataField(fields, index, 'name', $event.target.value))">
        <select :aria-label="t('Type')" :value="field.type" :disabled="locked"
                @change="change(setDataField(fields, index, 'type', $event.target.value))">
          <option v-for="kind in DATA_TYPES" :key="kind" :value="kind">{{ t(TYPE_LABELS[kind]) }}</option>
        </select>
        <template v-if="!locked">
          <button type="button" class="btn icon ghost" :aria-label="t('Move up')" :disabled="index === 0"
                  @click="change(moveField(fields, index, -1))">↑</button>
          <button type="button" class="btn icon ghost" :aria-label="t('Move down')" :disabled="index === fields.length - 1"
                  @click="change(moveField(fields, index, 1))">↓</button>
          <button type="button" class="btn icon ghost" :aria-label="t('Remove the field')"
                  @click="change(removeField(fields, index))">×</button>
        </template>
      </span>
      <input :aria-label="t('What it means')" :placeholder="t('What it means (the model reads it)')"
             :value="field.description" :readonly="locked" maxlength="500"
             @change="change(setDataField(fields, index, 'description', $event.target.value))">
    </div>
    <button v-if="!locked" type="button" class="btn small" data-data-field-add
            @click="change(addDataField(fields))">+ {{ t("Add a field") }}</button>
  </fieldset>
</template>
