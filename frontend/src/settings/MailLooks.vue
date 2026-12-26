<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The looks of an Email received step (TODO, 3. 12.): when Flowyard last looked at its mailbox in each environment
     that looks, and how it ended; read when the window opens. -->
<script setup>
import { onMounted, ref } from "vue";
import { PLACES } from "../run/history.js";
import { t } from "../texts.js";
import { api } from "../api.js";
import { lines } from "./mailLooks.js";

const props = defineProps({
  node: { type: Object, required: true },
  workflow: { type: String, required: true },
});
const found = ref(null);
const problem = ref("");

onMounted(async () => {
  try {
    found.value = lines((await api.mailLooks(props.workflow, props.node.id)).looks);
  } catch {
    problem.value = t("The looks could not be read.");
  }
});
</script>

<template>
  <section class="settings-addresses" data-mail-looks>
    <h3 class="settings-addresses-title">{{ t("Looks at the mailbox") }}</h3>
    <p v-if="found && !found.length" class="settings-note">{{ t("It looks once the workflow is saved and switched on.") }}</p>
    <p v-for="one in found || []" :key="one.environment" class="settings-note" :data-mail-look="one.environment"
       :class="{ 'settings-problem': one.failed }">
      <strong>{{ t(PLACES[one.environment]) }}:</strong> {{ one.text }}</p>
    <p v-if="problem" class="settings-problem" role="alert">{{ problem }}</p>
  </section>
</template>
