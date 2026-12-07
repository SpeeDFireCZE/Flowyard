<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Approval's People and groups (plan 35): the users and groups of the instance as the dialog Members offers them,
     ticked; a value no longer offered stays listed by its value, so nothing chosen is lost unseen. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { api } from "../api.js";
import { peopleValue } from "../run/approval.js";
import { t } from "../texts.js";

const props = defineProps({
  param: { type: Object, required: true },
  value: { type: Array, default: () => [] },
  workflow: { type: String, default: "" },
  locked: { type: Boolean, default: false },
  invalid: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const offered = ref(null);
const query = ref("");
const chosen = computed(() => peopleValue(props.value));
const shown = computed(() => {
  const known = offered.value || [];
  const missing = chosen.value.filter((one) => !known.some((choice) => choice.value === one))
    .map((one) => ({ value: one, name: one }));
  const words = query.value.trim().toLowerCase();
  return [...known, ...missing].filter((one) => !words || one.name.toLowerCase().includes(words));
});

onMounted(() => {
  if (!props.workflow) return;
  api.approvers(props.workflow).then((found) => (offered.value = found.choices)).catch(() => (offered.value = []));
});

function toggle(value, on) {
  emit("change", on ? peopleValue([...chosen.value, value]) : chosen.value.filter((one) => one !== value));
}
</script>

<template>
  <fieldset class="settings-people" data-people :aria-invalid="invalid ? 'true' : null">
    <legend>{{ param.label }}</legend>
    <input v-model="query" type="search" class="settings-people-search" :placeholder="t('Search people and groups')"
           :aria-label="t('Search people and groups')">
    <p v-if="offered === null" class="hint">{{ t("Loading…") }}</p>
    <div class="settings-people-list">
      <label v-for="one in shown" :key="one.value" class="check-line">
        <input type="checkbox" :value="one.value" :checked="chosen.includes(one.value)" :disabled="locked"
               @change="toggle(one.value, $event.target.checked)">
        <span>{{ one.name }}</span>
      </label>
    </div>
  </fieldset>
</template>

<!-- not scoped: VariablesPicker draws its list with the same classes -->
<style>
.settings-people { border: 0; padding: 0; margin: 0; min-width: 0; }
.settings-people legend { font-weight: 600; margin-bottom: 6px; }
.settings-people-search { width: 100%; margin-bottom: 6px; }
.settings-people-list { max-height: 220px; overflow-y: auto; display: grid; gap: 2px; }
</style>
