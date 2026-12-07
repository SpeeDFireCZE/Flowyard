<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The step's window as the workflow's author will see it (plan 61), drawn from the draft as it is typed: its name
     and sentence, the operation to choose, the fields that operation shows (with their hints) and the sign-in. Only
     a picture: what is typed into it goes nowhere. -->
<script setup>
import { computed, ref } from "vue";
import { t } from "../texts.js";
import { previewOf } from "./stages.js";

const props = defineProps({
  data: { type: Object, required: true },
  kinds: { type: Array, default: () => [] },
});
const operation = ref("");
const shown = computed(() => previewOf(props.data, operation.value));
const kindName = computed(() => props.kinds.find((one) => one.kind === shown.value.signIn?.kind)?.label
  || shown.value.signIn?.kind || "");

function choicesOf(field) {
  return Array.isArray(field.choices) ? field.choices : [];
}
</script>

<template>
  <aside class="maker-window card" :aria-label="t('The step as its user sees it')" data-maker-step-preview>
    <p class="maker-window-tag">{{ t("The step as its user sees it") }}</p>
    <div class="maker-window-head">
      <strong class="maker-window-name">{{ shown.name || t("Unnamed step") }}</strong>
      <span v-if="shown.description" class="hint">{{ shown.description }}</span>
    </div>
    <div v-if="shown.operations.length" class="settings-field">
      <label for="maker-window-operation">{{ t("Operation") }}</label>
      <select id="maker-window-operation" :value="shown.operation" @change="operation = $event.target.value">
        <option v-for="one in shown.operations" :key="one.name" :value="one.name">{{ one.label }}</option>
      </select>
    </div>
    <div v-for="field in shown.fields" :key="field.name" class="settings-field" :data-maker-window-field="field.name">
      <label v-if="field.kind !== 'switch'" :for="`maker-window-${field.name}`">{{ field.label || field.name }}<span v-if="field.required" aria-hidden="true"> *</span></label>
      <select v-if="field.kind === 'choice'" :id="`maker-window-${field.name}`" tabindex="-1">
        <option v-for="choice in choicesOf(field)" :key="choice" :selected="choice === field.default">{{ choice }}</option>
      </select>
      <label v-else-if="field.kind === 'switch'" class="check-line">
        <input type="checkbox" :checked="field.default === true" tabindex="-1">{{ field.label || field.name }}</label>
      <textarea v-else-if="field.kind === 'json' || field.kind === 'pairs'" :id="`maker-window-${field.name}`"
                class="code" rows="2" tabindex="-1" readonly :value="field.kind === 'pairs' ? '' : field.default ?? ''" />
      <input v-else :id="`maker-window-${field.name}`" :type="field.kind === 'number' ? 'number' : 'text'" tabindex="-1"
             readonly :value="field.default ?? ''">
      <p v-if="field.hint" class="hint">{{ field.hint }}</p>
    </div>
    <p v-if="!shown.fields.length && !shown.operations.length" class="hint">{{ t("No field to fill in: the step always does the same.") }}</p>
    <div v-if="shown.signIn" class="settings-field">
      <label for="maker-window-credential">{{ t("Sign-in") }}<span v-if="shown.signIn.required" aria-hidden="true"> *</span></label>
      <select id="maker-window-credential" tabindex="-1">
        <option>{{ t("Choose a credential: {kind}", { kind: kindName }) }}</option>
      </select>
    </div>
  </aside>
</template>
