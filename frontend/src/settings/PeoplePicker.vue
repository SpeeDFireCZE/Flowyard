<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Approval's People and groups (plan 35): the users and groups of the instance as the dialog Members offers them,
     ticked; a value no longer offered stays listed by its value, so nothing chosen is lost unseen. -->
<script setup>
import { computed, ref } from "vue";
import { api } from "../api.js";
import { t } from "../texts.js";
import Unlisted from "./Unlisted.vue";
import { PERSON, onceEach, ticked } from "./ticked.js";
import { useList } from "./useList.js";

const props = defineProps({
  param: { type: Object, required: true },
  value: { type: Array, default: () => [] },
  workflow: { type: String, default: "" },
  locked: { type: Boolean, default: false },
  invalid: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const { list: offered, failed, load } = useList(() => api.approvers(props.workflow));
const query = ref("");
const chosen = computed(() => onceEach(props.value, PERSON));
const shown = computed(() => {
  const known = offered.value || [];
  const missing = chosen.value.filter((one) => !known.some((choice) => choice.value === one))
    .map((one) => ({ value: one, name: one }));
  const words = query.value.trim().toLowerCase();
  return [...known, ...missing].filter((one) => !words || one.name.toLowerCase().includes(words));
});
</script>

<template>
  <fieldset class="settings-people" data-people :aria-invalid="invalid ? 'true' : null">
    <legend>{{ param.label }}</legend>
    <input v-model="query" type="search" class="settings-people-search" :placeholder="t('Search people and groups')"
           :aria-label="t('Search people and groups')">
    <Unlisted v-if="failed" @again="load" />
    <p v-else-if="offered === null" class="hint">{{ t("Loading…") }}</p>
    <div class="settings-people-list">
      <label v-for="one in shown" :key="one.value" class="check-line">
        <input type="checkbox" :value="one.value" :checked="chosen.includes(one.value)" :disabled="locked"
               @change="emit('change', ticked(chosen, [one.value], $event.target.checked))">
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
