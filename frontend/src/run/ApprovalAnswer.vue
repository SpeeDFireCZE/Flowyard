<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The run of the editor's content waits for an approval (plan 35, spec 4): its runner answers here, without the
     link (the test of one's own workflow without a phone); a comment when the request takes one. -->
<script setup>
import { ref } from "vue";
import { runs } from "../api.js";
import { whyRefused } from "../saving.js";
import { t } from "../texts.js";

const props = defineProps({ run: { type: Number, required: true }, commentOn: { type: Boolean, default: false } });
const emit = defineEmits(["answered"]);
const comment = ref("");
const busy = ref(false);
const problem = ref("");

async function answer(choice) {
  busy.value = true;
  problem.value = "";
  const { status, body } = await runs.answer(props.run, choice, comment.value.trim());
  busy.value = false;
  if (status === 200 || status === 409) emit("answered"); // 409: answered meanwhile, through the link
  else problem.value = whyRefused(status, body);
}
</script>

<template>
  <div class="approval-answer" role="group" :aria-label="t('Answer the request')" data-approval-answer>
    <input v-if="commentOn" v-model="comment" type="text" maxlength="2000" class="approval-comment"
           :placeholder="t('Comment (optional)')" :aria-label="t('Comment (optional)')">
    <button type="button" class="btn small primary" :disabled="busy" data-approve @click="answer('approved')">
      {{ t("Approve") }}</button>
    <button type="button" class="btn small" :disabled="busy" data-reject @click="answer('rejected')">{{ t("Reject") }}</button>
    <span v-if="problem" class="approval-problem" role="alert">{{ problem }}</span>
  </div>
</template>

<style scoped>
.approval-answer { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 6px 16px;
  border-bottom: 1px solid var(--line); background: var(--surface); }
.approval-comment { flex: 1 1 220px; max-width: 420px; }
.approval-problem { color: var(--danger); font-size: 13px; }
</style>
