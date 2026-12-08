<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A sticky note on the canvas (plan 62): its text as written, line breaks kept, never read as HTML. A stuck one
     moves with its step (FlowView places it), a free one is dragged as a step is. -->
<script setup>
defineProps({ data: { type: Object, required: true } });
</script>

<template>
  <div class="note-card" :class="{ 'note-stuck': data.stuck, 'note-free': !data.stuck }" :data-note="data.id"
       role="note">{{ data.text }}</div>
</template>

<style scoped>
/* a sticky note's paper (tokens --note-*, both themes; contrast in tests/test_contrast.py) */
.note-card {
  box-sizing: border-box;
  width: 220px;
  min-height: 44px;
  padding: 10px 12px;
  border: 1px solid var(--note-line);
  border-radius: 6px;
  background: var(--note-bg);
  color: var(--note-fg);
  font-size: 13px;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  box-shadow: 0 6px 16px -8px rgba(0, 0, 0, 0.45);
}
.note-free { cursor: grab; }
</style>
