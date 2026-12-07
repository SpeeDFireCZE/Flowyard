<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One icon of canvas/icons.js (24 × 24): drawn by a stroke, or filled. Its words go on its button, never here. -->
<script setup>
defineProps({ path: { type: String, required: true }, filled: { type: Boolean, default: false },
  size: { type: Number, default: 18 } });
</script>

<template>
  <svg :width="size" :height="size" viewBox="0 0 24 24" :fill="filled ? 'currentColor' : 'none'"
       :stroke="filled ? 'none' : 'currentColor'" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"
       aria-hidden="true"><path :d="path" /></svg>
</template>
