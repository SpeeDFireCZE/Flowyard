<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The canvas (see index.js): the view, which makes its own flow (setupVueFlow); fitView,
     zoomIn, zoomOut and centre() pass through. Not <VueFlowProvider>: in @xyflow/vue 2.0.3 its
     Boolean props have no default, so Vue turns every one not given into false and the flow
     neither pans nor zooms by drag, wheel or pinch (found on a phone, 27. 11. 2026). -->
<script setup>
import { ref } from "vue";
import "@xyflow/vue/dist/style.css";
import FlowView from "./FlowView.vue";

defineOptions({ inheritAttrs: false }); // the attributes and listeners go to the view
const view = ref(null);
defineExpose({
  fitView: () => view.value?.fitView(),
  zoomIn: () => view.value?.zoomIn(),
  zoomOut: () => view.value?.zoomOut(),
  centre: () => view.value?.centre() ?? { x: 0, y: 0 },
  aim: () => view.value?.aim() ?? { x: 0, y: 0 },
  show: (id) => view.value?.show(id),
  select: (ids) => view.value?.select(ids),
  sizeOf: (id) => view.value?.sizeOf(id) ?? null,  // a step's or a note's box as measured (plan 80: placing.js)
});
</script>

<template>
  <FlowView ref="view" v-bind="$attrs" />
</template>
