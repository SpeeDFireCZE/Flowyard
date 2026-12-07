<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A connection on the canvas (design of the editor, E7): a curve between an output and an input,
     easy to hit with a finger (a wide invisible band), and while it is selected a toolbar at its
     middle: Turn off (Turn on when it is off) and Delete. A connection turned off is drawn dashed
     (the class step-edge-off, set by FlowView); over a run, the
     items it carried in words, a label of its own just under its middle (an HTML label with a
     background: the library's label of an SVG text let the line run through it; plan 16). What the buttons do goes up through what FlowView
     provides; a read-only editor shows no toolbar. The icons are Flowyard's own, drawn as those of
     _icons.html. -->
<script setup>
import { BIN, POWER } from "./icons.js";
import Icon from "./Icon.vue";
import { computed, inject } from "vue";
import { BaseEdge, EdgeLabelRenderer, EdgeToolbar, getBezierPath, useVueFlowStore } from "@xyflow/vue";
import { t } from "../texts.js";
import { EDGE_ACTIONS } from "./edgeActions.js";

defineOptions({ inheritAttrs: false }); // the library passes more than a connection needs
const props = defineProps({
  id: { type: String, required: true },
  sourceX: { type: Number, required: true },
  sourceY: { type: Number, required: true },
  targetX: { type: Number, required: true },
  targetY: { type: Number, required: true },
  sourcePosition: { type: String, default: "right" },
  targetPosition: { type: String, default: "left" },
  markerEnd: { type: String, default: undefined },
  data: { type: Object, default: () => ({}) },
});
const actions = inject(EDGE_ACTIONS);
const store = useVueFlowStore();
// The band a finger hits: 32 screen pixels at any zoom, at most 128 in the flow (review M3).
const band = computed(() => Math.min(128, Math.max(24, 32 / (store.transform[2] || 1))));
const curve = computed(() => getBezierPath({
  sourceX: props.sourceX, sourceY: props.sourceY, sourcePosition: props.sourcePosition,
  targetX: props.targetX, targetY: props.targetY, targetPosition: props.targetPosition,
}));
const off = computed(() => Boolean(props.data?.disabled));
</script>

<template>
  <BaseEdge :id="id" :path="curve[0]" :marker-end="markerEnd" :interaction-width="band" />
  <EdgeLabelRenderer v-if="data?.label">
    <div class="edge-count nodrag nopan" :class="{ 'edge-count-idle': !data.count }" data-edge-count
         :style="{ transform: `translate(-50%, 6px) translate(${curve[1]}px, ${curve[2]}px)` }">{{ data.label }}</div>
  </EdgeLabelRenderer>
  <!-- above the line, clear of its band (the selected connection is lifted over the toolbar's layer) -->
  <EdgeToolbar v-if="!actions.readOnly.value && actions.alone.value" :edge-id="id" :x="curve[1]" :y="curve[2]" align-y="bottom">
    <div class="edge-toolbar nopan nodrag" @click.stop @pointerdown.stop>
      <button type="button" class="edge-tool" :class="{ 'edge-tool-off': off }" data-edge-switch
              :aria-label="off ? t('Turn on the connection') : t('Turn off the connection')"
              :title="off ? t('Turn on the connection') : t('Turn off the connection')"
              @click="actions.switchEdge(id)">
        <Icon :path="POWER" />
      </button>
      <button type="button" class="edge-tool edge-tool-danger" data-edge-remove :aria-label="t('Delete the connection')"
              :title="t('Delete the connection')" @click="actions.remove(id)">
        <Icon :path="BIN" />
      </button>
    </div>
  </EdgeToolbar>
</template>
