<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- How many items meet a condition, or all of them together, or match no case of Switch (plan 93), and for how many nobody can tell: a run
     would stop at those. -->
<script setup>
defineProps({ count: { type: Object, default: null } }); // {items, failed}, in words (settings/preview.js)
</script>

<template>
  <span v-if="count" class="condition-count" data-counted>{{ count.items }}<span v-if="count.failed" class="condition-problem"
    ><template v-if="count.items">, </template>{{ count.failed }}</span></span>
</template>
