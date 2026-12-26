<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A save of steps with credentials the person may not use asks first (plan 87; the owner, 26. 12. 2026): runs of a version
     act for who saved it, so the server never takes such a one. Take off and save takes them off the steps (one Undo puts
     them back) and saves; Cancel saves nothing and leaves the steps marked. -->
<script setup>
import { onMounted, ref } from "vue";
import { t } from "../texts.js";

defineProps({
  target: { type: String, required: true },  // uat | production
  items: { type: Array, required: true },  // {step, credential (null: one the person does not see), message: why}
});
const emit = defineEmits(["save", "cancel"]);
const box = ref(null);
onMounted(() => box.value?.showModal());
</script>

<template>
  <dialog ref="box" class="dialog dialog-narrow" closedby="closerequest" aria-labelledby="without-title"
          aria-describedby="without-text" data-without-credentials @cancel.prevent="emit('cancel')">
    <div class="dialog-form">
      <div class="dialog-head">
        <h2 id="without-title" class="dialog-title">{{ t("Save without these credentials?") }}</h2>
        <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="emit('cancel')">×</button>
      </div>
      <p id="without-text" class="dialog-text">{{ t("Runs of the version you save act for you. Saving takes the credentials you may not use off these steps:") }}</p>
      <ul class="without-list">
        <li v-for="(item, at) in items" :key="at">
          <strong>{{ item.step }}</strong>: {{ item.credential ?? t("a credential you do not see") }}
          <span class="hint">{{ item.message }}</span>
        </li>
      </ul>
      <p v-if="target === 'production'" class="hint">{{ t("Production takes only finished steps: where one needs a credential, choose one of yours there.") }}</p>
      <div class="dialog-foot">
        <button type="button" class="btn" autofocus @click="emit('cancel')">{{ t("Cancel") }}</button>
        <button type="button" class="btn danger" data-without-save @click="emit('save')">{{ t("Take off and save") }}</button>
      </div>
    </div>
  </dialog>
</template>
