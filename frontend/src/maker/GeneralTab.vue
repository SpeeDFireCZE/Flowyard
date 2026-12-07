<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker's What the step does (plan 60's General; plan 61): the step's name, description and icon (a built-in
     step's, or the custom one) first, each with a hint; its id, version, author, licence and homepage under More. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { t } from "../texts.js";
import { makerApi } from "./api.js";

const props = defineProps({ data: { type: Object, required: true }, problems: { type: Array, default: () => [] } });
const icons = ref([]);
// More open when one of its parts has a problem (an id or a version not right)
const moreOpen = computed(() => props.problems.some((one) => ["id", "version", "author", "license", "homepage"]
  .includes(one.part)));

onMounted(async () => {
  const found = await makerApi.nodeTypes();
  icons.value = (found.body?.items || []).filter((one) => !one.custom).map((one) => ({ type: one.type, label: one.label }));
});

function text(key) {
  return props.data[key] ?? "";
}

function set(key, value) {
  if (["description", "author", "license", "homepage"].includes(key) && value === "") delete props.data[key];
  else props.data[key] = value;
}
</script>

<template>
  <div class="maker-form" data-maker-general>
    <div class="settings-field">
      <label for="maker-name">{{ t("Name") }}</label>
      <input id="maker-name" :value="text('name')" maxlength="60" aria-describedby="maker-name-hint"
             @input="set('name', $event.target.value)">
      <p id="maker-name-hint" class="hint">{{ t("What the editor's list of steps and the canvas call it, such as Cloudflare.") }}</p>
    </div>
    <div class="settings-field">
      <label for="maker-description">{{ t("Description") }}</label>
      <textarea id="maker-description" rows="2" :value="text('description')" maxlength="500" aria-describedby="maker-description-hint"
                @input="set('description', $event.target.value)" />
      <p id="maker-description-hint" class="hint">{{ t("One sentence on what it does, under its name in the list of steps.") }}</p>
    </div>
    <div class="settings-field">
      <label for="maker-icon">{{ t("Icon") }}</label>
      <select id="maker-icon" :value="text('icon') || 'custom'" @change="set('icon', $event.target.value)">
        <option value="custom">{{ t("A custom step") }}</option>
        <option v-for="one in icons" :key="one.type" :value="one.type">{{ one.label }}</option>
      </select>
    </div>
    <details class="maker-more" :open="moreOpen" data-maker-more>
      <summary>{{ t("More: id, version, author") }}</summary>
    <div class="maker-two">
      <div class="settings-field">
        <label for="maker-id">{{ t("Id") }}</label>
        <input id="maker-id" class="code" :value="text('id')" maxlength="80" aria-describedby="maker-id-hint"
               spellcheck="false" @input="set('id', $event.target.value.trim().toLowerCase())">
        <p id="maker-id-hint" class="hint">{{ t("Like author.name: small letters, digits, - and dots. It stays with the step for good.") }}</p>
      </div>
      <div class="settings-field">
        <label for="maker-version">{{ t("Version") }}</label>
        <input id="maker-version" class="code" :value="text('version')" maxlength="20" aria-describedby="maker-version-hint"
               spellcheck="false" @input="set('version', $event.target.value.trim())">
        <p id="maker-version-hint" class="hint">{{ t("Like 1.2.0. A version once installed never changes.") }}</p>
      </div>
    </div>
    <div class="maker-two">
      <div class="settings-field">
        <label for="maker-author">{{ t("Author") }}</label>
        <input id="maker-author" :value="text('author')" maxlength="500" @input="set('author', $event.target.value)">
      </div>
      <div class="settings-field">
        <label for="maker-license">{{ t("Licence") }}</label>
        <input id="maker-license" :value="text('license')" maxlength="500" @input="set('license', $event.target.value)">
      </div>
    </div>
    <div class="settings-field">
      <label for="maker-homepage">{{ t("Homepage") }}</label>
      <input id="maker-homepage" type="url" :value="text('homepage')" maxlength="500" @input="set('homepage', $event.target.value)">
    </div>
    </details>
  </div>
</template>
