<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The tokens of a Webhook step that requires one (plan 28; the owner, 30. 11.): made by Flowyard when the switch
     is turned on (or when the panel opens with it on and some are missing), each with Copy and New token; one who
     only reads the workflow sees that it requires a token, never the token. -->
<script setup>
import { computed, ref, watch } from "vue";
import { t } from "../texts.js";
import { api } from "../api.js";
import { copyText } from "./clipboard.js";
import { ENVIRONMENTS, ensureTokens, panelOf, renewAndRead } from "./webhookTokens.js";

const props = defineProps({
  node: { type: Object, required: true },
  workflow: { type: [Number, String], default: null },
  locked: { type: Boolean, default: false },
});
const LABELS = { production: "Production", uat: "UAT and test" };
const panel = computed(() => (props.workflow ? panelOf(props.node, props.locked) : "none"));
const tokens = ref({});
const problem = ref("");
const asking = ref(""); // the environment whose New token waits for its confirmation
const copied = ref("");

// Once when the switch turns on or another step opens, never at each change of the step (a new node object):
// one call at a time (review of plan 28, I4).
let loading = null;
async function load() {
  problem.value = "";
  if (panel.value !== "tokens" || loading) return;
  loading = ensureTokens(api, props.workflow, props.node.id);
  try {
    tokens.value = await loading;
  } catch (error) {
    problem.value = error.message || t("The tokens could not be read.");
  } finally {
    loading = null;
  }
}
watch([() => panel.value, () => props.node.id], load, { immediate: true });

async function renew(environment) {
  asking.value = "";
  try {
    tokens.value = await renewAndRead(api, props.workflow, props.node.id, environment);
    copied.value = "";
    problem.value = ""; // an earlier refusal is over (review of plan 28, minor 2)
  } catch (error) {
    problem.value = error.message;
  }
}

async function copy(environment, event) {
  await copyText(tokens.value[environment], event.target.closest(".settings-token")?.querySelector("input"));
  copied.value = environment;
}
</script>

<template>
  <section v-if="panel !== 'none'" class="settings-addresses settings-tokens" data-webhook-tokens>
    <h3 class="settings-addresses-title">{{ t("Tokens") }}</h3>
    <p v-if="panel === 'required'" class="settings-note" data-token-required>{{ t("Requires a token.") }}</p>
    <template v-else>
      <div v-for="environment in ENVIRONMENTS" :key="environment" class="settings-address settings-token"
           :data-token="environment">
        <span class="settings-address-kind">{{ t(LABELS[environment]) }}</span>
        <span class="settings-address-line">
          <input class="settings-address-url" :value="tokens[environment] || ''" readonly
                 :aria-label="t(LABELS[environment])" :placeholder="t('Making the token…')">
          <button type="button" class="btn small" :data-token-copy="environment" :disabled="!tokens[environment]"
                  @click="copy(environment, $event)">{{ copied === environment ? t("Copied.") : t("Copy") }}</button>
          <button v-if="asking !== environment" type="button" class="btn small" :data-token-renew="environment"
                  :disabled="!tokens[environment]" @click="asking = environment">{{ t("New token") }}</button>
        </span>
        <span v-if="asking === environment" class="settings-token-confirm" role="group" :aria-label="t('New token')">
          <span class="hint">{{ t("The old token stops working at once.") }}</span>
          <button type="button" class="btn small danger" :data-token-renew-yes="environment"
                  @click="renew(environment)">{{ t("Make a new token") }}</button>
          <button type="button" class="btn small" @click="asking = ''">{{ t("Keep it") }}</button>
        </span>
      </div>
      <p class="hint">{{ t("Callers send the header Authorization: Bearer <token>.") }}</p>
    </template>
    <p v-if="problem" class="settings-problem" role="alert">{{ problem }}</p>
  </section>
</template>
