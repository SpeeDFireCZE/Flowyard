<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The saved versions of a workflow (plan 30; the owner, 3. 12.): the newest first with who saved it, when, and
     whether it is the one in UAT or production. Each opens read-only, is compared with the editor, or is restored
     into the editor as an unsaved change; UAT and production are compared with each other. The owner, 7. 12.: what
     runs in production and in UAT is told first, each in a colour of its own, and its rows carry it; a version shows
     the name and notes given at its save. -->
<script setup>
import { computed, ref, watch } from "vue";
import { t } from "../texts.js";
import { api } from "../api.js";
import { when } from "../when.js";

const props = defineProps({
  workflow: { type: [Number, String], required: true },
  mayEdit: { type: Boolean, default: false },
});
const emit = defineEmits(["compare", "restore", "compare-deployed", "close"]);
const versions = ref(null);
const problem = ref("");

async function load() {
  try {
    versions.value = (await api.versions(props.workflow)).versions;
  } catch (error) {
    problem.value = error.message || t("The versions could not be read.");
  }
}
watch(() => props.workflow, load, { immediate: true });

// UAT and production hold two different versions (one version in both is a single row)
const deployedDiffer = computed(() => (versions.value || []).filter((one) => one.uat || one.production).length === 2);
// What runs where, told first: production, then UAT
const deployed = computed(() => ["production", "uat"].map((where) => ({ where,
  version: (versions.value || []).find((one) => one[where]) || null })));
const nameOf = (one) => one.title || t("Version {number}", { number: one.number });
</script>

<template>
  <aside class="store changes versions" tabindex="-1" :aria-label="t('Versions')" data-versions @keydown.esc="emit('close')">
    <div class="store-head">
      <h2>{{ t("Versions") }}</h2>
      <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="emit('close')">×</button>
    </div>
    <p v-if="problem" class="settings-problem" role="alert">{{ problem }}</p>
    <p v-else-if="!versions" class="store-hint">{{ t("Loading…") }}</p>
    <template v-else>
      <div class="versions-deployed">
        <div v-for="one in deployed" :key="one.where" class="version-deployed" :class="`is-${one.where}`"
             :data-deployed="one.where">
          <span class="version-env">{{ one.where === "production" ? t("Production") : t("UAT") }}</span>
          <strong v-if="one.version">{{ t("Version {number}", { number: one.version.number }) }}</strong>
          <span v-if="one.version && one.version.title" class="version-deployed-title">{{ one.version.title }}</span>
          <span v-if="!one.version" class="store-hint">{{ t("Not deployed") }}</span>
        </div>
      </div>
      <p v-if="deployedDiffer" class="store-hint">
        <button type="button" class="btn small" data-compare-deployed @click="emit('compare-deployed')">
          {{ t("Compare UAT with production") }}</button>
      </p>
      <div v-for="one in versions" :key="one.number" class="version-row"
           :class="{ 'is-production': one.production, 'is-uat': one.uat && !one.production, 'is-both': one.uat && one.production }"
           :data-version="one.number">
        <span class="version-title"><span class="version-number">{{ one.number }}</span>{{ nameOf(one) }}
          <span v-if="one.production" class="version-badge is-production" data-version-badge="production">{{ t("Production") }}</span>
          <span v-if="one.uat" class="version-badge is-uat" data-version-badge="uat">{{ t("UAT") }}</span></span>
        <span class="store-hint">{{ [one.saved_by, when(one.saved_at)].filter(Boolean).join(" · ") }}</span>
        <p v-if="one.note" class="version-note" data-version-note>{{ one.note }}</p>
        <span class="version-actions">
          <a class="btn small" :href="`/workflows/${workflow}/editor?version=${one.number}`" data-version-open>{{ t("Open") }}</a>
          <button type="button" class="btn small" data-version-compare @click="emit('compare', one.number)">
            {{ t("Compare with the editor") }}</button>
          <button v-if="mayEdit" type="button" class="btn small" data-version-restore @click="emit('restore', one.number)">
            {{ t("Restore into the editor") }}</button>
        </span>
      </div>
    </template>
  </aside>
</template>
