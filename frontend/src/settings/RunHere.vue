<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Run in the head of a step's window (plan 99; the owner, 1. 1. 2027): to this step, or the whole workflow from the
     arrow, without closing the window; while a run goes on it is Stop. With several starts it asks here which one
     begins. -->
<script setup>
import { computed, nextTick, ref } from "vue";
import BarMenu from "../BarMenu.vue";
import StartChoice from "../StartChoice.vue";
import Icon from "../canvas/Icon.vue";
import { PLAY, STOP } from "../canvas/icons.js";
import { pressedOnce } from "../menu.js";
import { t } from "../texts.js";

const props = defineProps({
  runButton: { type: Object, required: true }, // {goesOn, isHeld, words}: as the one of the bar (App.vue)
  starts: { type: Array, default: null }, // those to choose from, when the run asked for here may begin with several
  stepIsOff: { type: Boolean, default: false }, // no run to it then, as on the canvas
});
const emit = defineEmits(["run-to", "run-all", "stop-run", "start-with"]); // start-with: a start's id, null for none of them

const words = computed(() => {
  if (props.runButton.goesOn) return props.runButton.words;
  return props.stepIsOff ? t("Run the whole workflow") : t("Run to this step");
});
// After everything that is asked for here the keyboard is on the button, unless there are starts to choose from: what was pressed in the menu or among the
// starts is gone by then, and Safari gives no focus to a button that is pressed. Run and Stop are one button, which is never disabled: another one in its
// place, or one disabled for a moment, lost the focus.
const button = ref(null);
async function ask(...asked) {
  emit(...asked);
  await nextTick();
  if (!props.starts) button.value?.focus({ preventScroll: true });
}
function press() {
  if (props.runButton.isHeld) return;
  if (props.runButton.goesOn) ask("stop-run");
  else if (props.stepIsOff) ask("run-all");
  else ask("run-to");
}
function onEscape(event) {
  if (!props.starts) return;  // the window's own
  event.stopPropagation();
  ask("start-with", null);
}
</script>

<template>
  <span class="run-here" data-window-run @keydown.esc="onEscape">
    <span class="run-here-buttons">
      <button ref="button" type="button" class="btn small" data-run-here :aria-disabled="runButton.isHeld ? 'true' : null" @click="press"
              @keydown.enter="pressedOnce">
        <Icon :path="runButton.goesOn ? STOP : PLAY" filled :size="14" />
        {{ words }}</button>
      <!-- a press of the arrow puts the choice of a start away -->
      <BarMenu v-if="!stepIsOff" arrow-only :label="t('More ways to run')" :disabled="runButton.goesOn || runButton.isHeld" data-run-here-more
               @click="emit('start-with', null)">
        <button type="button" role="menuitem" class="btn small" data-run-here-all @click="ask('run-all')">{{ t("Run the whole workflow") }}</button>
      </BarMenu>
    </span>
    <StartChoice v-if="starts" :starts="starts" @choose="(id) => ask('start-with', id)">
      <span class="settings-note" aria-hidden="true">{{ t("Start with") }}</span>
    </StartChoice>
  </span>
</template>
