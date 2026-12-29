<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Whether something is met: a condition, a group of them, all of them (plans 92 and 94); null when nobody can tell. -->
<script setup>
import { t } from "../texts.js";

defineProps({ holds: { type: null, required: true } });
</script>

<template>
  <strong v-if="holds === null" class="condition-holds is-unknown">{{ t("Cannot be worked out") }}</strong>
  <strong v-else class="condition-holds" :class="{ 'is-met': holds }">{{ holds ? t("Met#a condition") : t("Not met#a condition") }}</strong>
</template>
