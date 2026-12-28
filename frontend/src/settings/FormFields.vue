<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A form's fields (plan 29; formFields.js): rows of kind, label, name, required, hint, a choice's options and the
     earlier field's value one is shown by (plans 44 and 76); each change a new list for the window to commit. -->
<script setup>
import { ref } from "vue";
import { focusBeside } from "../focusBack.js";
import { t } from "../texts.js";
import { FIELD_KINDS, FORM_CONDITIONS, MAX_HINT, MAX_LABEL, NO_VALUE_CONDITIONS, addField, conditionChoices, moveField,
  removeField, setCondition, setField } from "./formFields.js";
import { vStored } from "./stored.js";

const props = defineProps({
  label: { type: String, required: true },
  fields: { type: Array, required: true },
  locked: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const KIND_LABELS = { text: "Text", long_text: "Long text", number: "Number", email: "Email", date: "Date",
  choice: "Choice from a list", checkbox: "Checkbox", file: "File", page: "Next page" };
// a condition's words, as IF's (nodes/conditions.OPERATOR_LABELS; plan 76)
const OPERATOR_WORDS = { equals: "equals", not_equals: "does not equal", contains: "contains",
  not_contains: "does not contain", starts_with: "starts with", ends_with: "ends with", is_empty: "is empty",
  is_not_empty: "is not empty" };
const root = ref(null);
const change = (fields) => emit("change", fields);
const set = (index, what, value) => change(setField(props.fields, index, what, value));
const showBy = (index, condition) => change(setCondition(props.fields, index, condition));
// the field a field's condition names (plan 44)
const controllerOf = (field) => props.fields.find((one) => one.name === field.show_if.field);

function remove(index) {
  change(removeField(props.fields, index));
  focusBeside(root.value, index);
}
</script>

<template>
  <fieldset ref="root" class="settings-form-fields" data-form-fields>
    <legend class="field-label">{{ label }}</legend>
    <p v-if="!fields.length" class="hint">{{ t("No field yet.") }}</p>
    <div v-for="(field, index) in fields" :key="index" class="settings-form-field" :data-form-field="index"
         role="group" :aria-label="`${index + 1}. ${field.label || field.name}`">
      <span class="settings-form-field-line">
        <select :aria-label="t('Kind of the field')" :value="field.kind" :disabled="locked"
                @change="set(index, 'kind', $event.target.value)">
          <option v-for="kind in FIELD_KINDS" :key="kind" :value="kind">{{ t(KIND_LABELS[kind]) }}</option>
        </select>
        <input v-stored="field.label" :aria-label="t('Label')" :placeholder="t('Label')" :readonly="locked" :maxlength="MAX_LABEL"
               @change="set(index, 'label', $event.target.value)">
        <input v-stored="field.name" :aria-label="t('Name in the item')" :placeholder="t('Name in the item')"
               :readonly="locked" class="code" spellcheck="false" maxlength="64"
               @change="set(index, 'name', $event.target.value)">
      </span>
      <span class="settings-form-field-line">
        <label class="check-line"><input type="checkbox" :checked="field.required" :disabled="locked"
               @change="set(index, 'required', $event.target.checked)">
          <span>{{ t("Required") }}</span></label>
        <input v-stored="field.hint" :aria-label="t('Hint')" :placeholder="t('Hint')" :readonly="locked" :maxlength="MAX_HINT"
               @change="set(index, 'hint', $event.target.value)">
        <template v-if="!locked">
          <button type="button" class="btn icon ghost" :aria-label="t('Move up')" :disabled="index === 0"
                  @click="change(moveField(fields, index, -1))">↑</button>
          <button type="button" class="btn icon ghost" :aria-label="t('Move down')" :disabled="index === fields.length - 1"
                  @click="change(moveField(fields, index, 1))">↓</button>
          <button type="button" class="btn icon ghost" data-remove-row :aria-label="t('Remove the field')"
                  @click="remove(index)">×</button>
        </template>
      </span>
      <!-- shown only when an earlier field has a value (plan 44) -->
      <span v-if="field.kind !== 'page' && conditionChoices(fields, index).length" class="settings-form-field-line"
            data-form-condition>
        <label class="check-line"><input type="checkbox" :checked="Boolean(field.show_if)" :disabled="locked"
               @change="showBy(index, $event.target.checked ? { field: conditionChoices(fields, index).at(-1).name, is: '' } : null)">
          <span>{{ t("Show only when") }}</span></label>
        <template v-if="field.show_if">
          <select :aria-label="t('Field')" :value="field.show_if.field" :disabled="locked"
                  @change="showBy(index, { field: $event.target.value, is: '' })">
            <option v-for="one in conditionChoices(fields, index)" :key="one.name" :value="one.name">{{ one.label || one.name }}</option>
          </select>
          <!-- by a condition (plan 76); a checkbox's Ticked or Not ticked says it already -->
          <select v-if="controllerOf(field)?.kind !== 'checkbox'" :aria-label="t('Condition')"
                  :value="field.show_if.operator || 'equals'" :disabled="locked" data-form-condition-operator
                  @change="showBy(index, { ...field.show_if, operator: $event.target.value })">
            <option v-for="one in FORM_CONDITIONS" :key="one" :value="one">{{ t(OPERATOR_WORDS[one]) }}</option>
          </select>
          <template v-if="NO_VALUE_CONDITIONS.includes(field.show_if.operator)" />
          <select v-else-if="['choice', 'checkbox'].includes(controllerOf(field)?.kind)" :aria-label="t('Has the value')"
                  :value="field.show_if.is" :disabled="locked" @change="showBy(index, { ...field.show_if, is: $event.target.value })">
            <template v-if="controllerOf(field).kind === 'checkbox'">
              <option value="on">{{ t("Ticked") }}</option>
              <option value="">{{ t("Not ticked") }}</option>
            </template>
            <template v-else>
              <option value="">—</option>
              <option v-for="option in controllerOf(field).options" :key="option" :value="option">{{ option }}</option>
            </template>
          </select>
          <input v-else v-stored="field.show_if.is" :aria-label="t('Has the value')" :placeholder="t('Has the value')"
                 :readonly="locked" :maxlength="MAX_LABEL" @change="showBy(index, { ...field.show_if, is: $event.target.value })">
        </template>
      </span>
      <textarea v-if="field.kind === 'choice'" v-stored="field.options.join('\n')" :aria-label="t('Options, one a line')" rows="3"
                :placeholder="t('Options, one a line')" :readonly="locked"
                @change="set(index, 'options', $event.target.value)"></textarea>
    </div>
    <p v-if="fields.some((one) => one.kind === 'file')" class="hint" data-files-hint>
      {{ t("A step takes a file by its name in the item. How long the files stay, you choose on the workflow's page: Details, Files of its runs.") }}</p>
    <button v-if="!locked" type="button" class="btn small" data-form-field-add data-add-row
            @click="change(addField(fields, 'text'))">+ {{ t("Add a field") }}</button>
  </fieldset>
</template>
