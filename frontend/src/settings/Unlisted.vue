<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A list of the window that could not be loaded: said, with another try. It was shown as an empty one: a person's own
     credential as one they may not use, "The project has no variables yet" (audit of 24. 12. 2026). -->
<script setup>
import { t } from "../texts.js";

const emit = defineEmits(["again"]);
</script>

<template>
  <p class="settings-problem" role="alert" data-unlisted>{{ t("A list could not be loaded.") }}
    <button type="button" class="btn small" @click="emit('again')">{{ t("Try again") }}</button></p>
</template>
