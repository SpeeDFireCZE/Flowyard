<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Which of several starts a run begins with (plan 19): under the button of the bar or of a step's window. The keyboard is
     on the first of them at once, so that a screen reader says what is asked, and goes back to where it was. -->
<script setup>
import { onBeforeUnmount, onMounted, ref } from "vue";
import { pressedOnce } from "./menu.js";
import { t } from "./texts.js";

defineProps({ starts: { type: Array, required: true } });
const emit = defineEmits(["choose"]); // a start's id
const box = ref(null);
const focusedBefore = document.activeElement;
onMounted(() => box.value.querySelector("button")?.focus());
onBeforeUnmount(() => {
  if (box.value.contains(document.activeElement)) focusedBefore?.focus({ preventScroll: true });
});
</script>

<template>
  <span ref="box" class="editor-run-choice" role="group" :aria-label="t('Start with')" data-start-choice @keydown.enter="pressedOnce">
    <slot />
    <button v-for="node in starts" :key="node.id" type="button" class="btn small" @click="emit('choose', node.id)">{{ node.name }}</button>
  </span>
</template>
