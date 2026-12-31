<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The tick under a command that leaves something in the background (the owner, 30. 12. 2026): ticked, the shell's wait stands at the end of the
     command, not ticked, it does not (waiting.js). A command that leaves nothing there has no tick. Locked, it says why: the command waits in a way of
     its own, or no wait can be added to it. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import { backgroundIn, setWait } from "./waiting.js";

const props = defineProps({
  command: { type: String, required: true }, // as it is being typed
  locked: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const background = computed(() => backgroundIn(props.command));
const hint = computed(() => {
  const { waits, isLocked, isBlind } = background.value;
  if (isLocked && waits) return t("The command waits by itself: there is a wait in it.");
  if (isLocked) return t("The step does not wait for what runs in the background (&), and no wait can be added here. Write it into the command.");
  if (!isBlind) return t("Adds wait at the end. Without it the step does not wait for the command in the background (&).");
  return t("Adds wait at the end. Without it the step does not wait for the commands in the background (&). When one of them fails, the step does not know.");
});
</script>

<template>
  <div v-if="background" class="settings-wait">
    <label class="check-line"><input type="checkbox" data-wait-for-all :checked="background.waits" :disabled="locked || background.isLocked" aria-describedby="hint-wait-for-all"
           @change="emit('change', setWait(command, $event.target.checked))"> <span>{{ t("Wait for the whole command") }}</span></label>
    <p id="hint-wait-for-all" class="hint">{{ hint }}</p>
  </div>
</template>
