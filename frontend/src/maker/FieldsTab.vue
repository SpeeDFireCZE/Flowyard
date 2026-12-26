<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker's Fields (plan 60): the step's own fields, added, moved and removed, of the kinds the file knows; Show
     the step's window opens the editor's own step window with them, as a workflow's author will see it. -->
<script setup>
import { ref } from "vue";
import { t } from "../texts.js";
import SettingsWindow from "../settings/SettingsWindow.vue";
import { vStored } from "../settings/stored.js";
import { makerApi } from "./api.js";
import JsonText from "./JsonText.vue";
import { NAME, addField, itemKey, moveItem, removeField, renameField } from "./draft.js";
import { expression } from "./stages.js";

const props = defineProps({
  data: { type: Object, required: true },
  draft: { type: Number, required: true },
  flush: { type: Function, required: true },
});
const KINDS = [["text", "Text"], ["choice", "Choice"], ["switch", "Switch"], ["number", "Number"], ["json", "JSON"],
  ["pairs", "Pairs of a name and a value"]];
const KIND_HINTS = { text: "A line of text; it may hold an expression.", choice: "One of a list you give.",
  switch: "On or off.", number: "A number.", json: "JSON, for a whole object or list.",
  pairs: "Pairs of a name and a value, such as headers." };
const adding = ref("text");
const refused = ref(null); // the field whose new name was not taken
const preview = ref(null);
const previewProblem = ref("");

function rename(index, value) {
  const name = value.trim();
  refused.value = NAME.test(name) && renameField(props.data, index, name) ? null : itemKey(props.data.fields[index]);
}

function setChoices(field, text) {
  field.choices = [...new Set(text.split("\n").map((one) => one.trim()).filter(Boolean))];
  if (!field.choices.includes(field.default)) field.default = field.choices[0];
}

// `value` as its kind keeps it: undefined or "" for none
function setDefault(field, value) {
  if (value === undefined || value === "") delete field.default;
  else field.default = field.kind === "number" ? Number(value) : value;
}

function setKind(field, kind) {
  field.kind = kind;
  delete field.default;
  if (kind === "choice") {
    field.choices = field.choices?.length ? field.choices : ["one"];
    field.default = field.choices[0];
  } else delete field.choices;
}

function setOptional(field, key, value) {
  if (value === "" || value === false) delete field[key];
  else field[key] = value;
}

async function showWindow() {
  previewProblem.value = await props.flush();
  if (previewProblem.value) return;
  const found = await makerApi.preview(props.draft);
  if (found.status !== 200) {
    previewProblem.value = t("The window shows once the step has no problem left: each stage lists its own.");
    return;
  }
  const type = found.body.type;
  const params = Object.fromEntries(type.params.map((param) => [param.name, param.default ?? null]));
  preview.value = { type, node: { id: "preview", name: props.data.name, type: type.type, type_version: 1,
    position: [0, 0], params, credentials: {}, settings: {} } };
}
</script>

<template>
  <div class="maker-list" data-maker-fields>
    <p v-if="!data.fields.length" class="hint">{{ t("No field yet. A field is what whoever uses the step fills in.") }}</p>
    <article v-for="(field, index) in data.fields" :key="itemKey(field)" class="maker-item" :data-maker-field="field.name">
      <div class="maker-item-head">
        <strong>{{ field.label || field.name }}</strong>
        <span class="hint">{{ t(KINDS.find((one) => one[0] === field.kind)?.[1] || field.kind) }}</span>
        <span class="maker-item-tools">
          <button type="button" class="btn small ghost" :disabled="index === 0" :aria-label="t('Move up')"
                  @click="moveItem(data.fields, index, -1)">↑</button>
          <button type="button" class="btn small ghost" :disabled="index === data.fields.length - 1"
                  :aria-label="t('Move down')" @click="moveItem(data.fields, index, 1)">↓</button>
          <button type="button" class="btn small ghost danger" :aria-label="t('Remove {name}', { name: field.label || field.name })"
                  @click="removeField(data, index)">✕</button>
        </span>
      </div>
      <div class="maker-two">
        <div class="settings-field">
          <label :for="`field-label-${index}`">{{ t("Label") }}</label>
          <input :id="`field-label-${index}`" :value="field.label" maxlength="60" :aria-describedby="`field-label-${index}-hint`"
                 @input="field.label = $event.target.value">
          <p :id="`field-label-${index}-hint`" class="hint">{{ t("What the window shows above the box, such as Zone ID.") }}</p>
        </div>
        <div class="settings-field">
          <label :for="`field-name-${index}`">{{ t("Name in expressions") }}</label>
          <input :id="`field-name-${index}`" class="code" :value="field.name" maxlength="40" spellcheck="false"
                 @change="rename(index, $event.target.value)">
          <p v-if="refused === itemKey(field)" class="settings-problem" role="alert">{{ t("Small letters, digits and _, starting with a letter, and no other field of that name.") }}</p>
          <p v-else class="hint">{{ t("In the blocks: {expression}", { expression: expression(`params.${field.name}`) }) }}</p>
        </div>
      </div>
      <div class="maker-two">
        <div class="settings-field">
          <label :for="`field-kind-${index}`">{{ t("Kind") }}</label>
          <select :id="`field-kind-${index}`" :value="field.kind" @change="setKind(field, $event.target.value)">
            <option v-for="one in KINDS" :key="one[0]" :value="one[0]">{{ t(one[1]) }}</option>
          </select>
          <p class="hint">{{ t(KIND_HINTS[field.kind] || "") }}</p>
        </div>
        <div class="settings-field">
          <label v-if="field.kind !== 'switch'" :for="`field-default-${index}`">{{ t("Default") }}</label>
          <select v-if="field.kind === 'choice'" :id="`field-default-${index}`" :value="field.default"
                  @change="setDefault(field, $event.target.value)">
            <option v-for="choice in field.choices" :key="choice" :value="choice">{{ choice }}</option>
          </select>
          <label v-else-if="field.kind === 'switch'" class="check-line">
            <input type="checkbox" :checked="field.default === true" @change="setDefault(field, $event.target.checked)">
            {{ t("On by default") }}</label>
          <JsonText v-else-if="field.kind === 'json'" :id="`field-default-${index}`" :value="field.default"
                    @change="(value) => setDefault(field, value)" />
          <input v-else-if="field.kind === 'number'" :id="`field-default-${index}`" v-stored="field.default" type="number"
                 @change="$event.target.validity.badInput || setDefault(field, $event.target.value)">
          <input v-else-if="field.kind === 'text'" :id="`field-default-${index}`" :value="field.default ?? ''"
                 @input="setDefault(field, $event.target.value)">
          <p v-else class="hint">{{ t("Empty at first.") }}</p>
        </div>
      </div>
      <div v-if="field.kind === 'choice'" class="settings-field">
        <label :for="`field-choices-${index}`">{{ t("Choices, one a line") }}</label>
        <textarea :id="`field-choices-${index}`" rows="3" :value="(field.choices || []).join('\n')"
                  @change="setChoices(field, $event.target.value)" />
      </div>
      <div class="settings-field">
        <label :for="`field-hint-${index}`">{{ t("Hint") }}</label>
        <input :id="`field-hint-${index}`" :value="field.hint || ''" maxlength="500"
               @input="setOptional(field, 'hint', $event.target.value)">
        <p class="hint">{{ t("A sentence under the box, as this one: where the person finds what to fill in.") }}</p>
      </div>
      <label class="check-line"><input type="checkbox" :checked="field.required === true"
                                       @change="setOptional(field, 'required', $event.target.checked)">{{ t("Required") }}</label>
    </article>
    <div class="maker-add">
      <label for="maker-field-kind" class="sr-only">{{ t("Kind of the new field") }}</label>
      <select id="maker-field-kind" v-model="adding">
        <option v-for="one in KINDS" :key="one[0]" :value="one[0]">{{ t(one[1]) }}</option>
      </select>
      <button type="button" class="btn" data-maker-add-field @click="addField(data, adding)">{{ t("Add a field") }}</button>
      <button type="button" class="btn ghost" data-maker-preview @click="showWindow">{{ t("Show the window of the step") }}</button>
    </div>
    <p v-if="previewProblem" class="settings-problem" role="alert">{{ previewProblem }}</p>
    <div v-if="preview" class="maker-preview" data-maker-preview-window>
      <SettingsWindow :node="preview.node" :type="preview.type" read-only @close="preview = null" />
    </div>
  </div>
</template>
