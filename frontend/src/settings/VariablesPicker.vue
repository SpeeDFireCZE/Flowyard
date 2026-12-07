<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The project's variables in a step (plan 36): Read variables ticks the names it reads (none: all of them), Write
     variable takes one name, offered from the project's or typed anew (the step makes it). A name no longer in the
     project stays listed, so nothing chosen goes unseen. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { api } from "../api.js";
import { t } from "../texts.js";
import { namesValue, ticked } from "./variables.js";

const props = defineProps({
  param: { type: Object, required: true },
  value: { type: [Array, String], default: null },
  workflow: { type: String, default: "" },
  locked: { type: Boolean, default: false },
  invalid: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const offered = ref(null);
const many = computed(() => props.param.kind === "variables");
const chosen = computed(() => (many.value ? namesValue(props.value) : []));
const listed = computed(() => {
  const known = (offered.value || []).map((one) => one.name);
  return [...known, ...chosen.value.filter((one) => !known.includes(one))];
});
const listId = computed(() => `variables-${props.param.name}`);

onMounted(() => {
  if (!props.workflow) return;
  api.variables(props.workflow).then((found) => (offered.value = found.choices)).catch(() => (offered.value = []));
});
</script>

<template>
  <fieldset v-if="many" class="settings-people" data-variables :aria-invalid="invalid ? 'true' : null">
    <legend>{{ param.label }}</legend>
    <p v-if="offered === null" class="hint">{{ t("Loading…") }}</p>
    <p v-else-if="!listed.length" class="hint">{{ t("The project has no variables yet (its page, Variables).") }}</p>
    <div class="settings-people-list">
      <label v-for="name in listed" :key="name" class="check-line">
        <input type="checkbox" :value="name" :checked="chosen.includes(name)" :disabled="locked"
               @change="emit('change', ticked(chosen, name, $event.target.checked))">
        <span><code>{{ name }}</code></span>
      </label>
    </div>
  </fieldset>
  <span v-else class="settings-variable">
    <label :for="`param-${param.name}`" class="field-label">{{ param.label }}<span v-if="param.required"
                                                                                    aria-hidden="true"> *</span></label>
    <input :id="`param-${param.name}`" type="text" :value="value || ''" :list="listId" :readonly="locked"
           :aria-invalid="invalid ? 'true' : null" data-variable-name spellcheck="false"
           @change="emit('change', $event.target.value.trim())">
    <datalist :id="listId"><option v-for="name in listed" :key="name" :value="name" /></datalist>
  </span>
</template>
