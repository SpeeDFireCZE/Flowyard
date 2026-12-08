<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A Jira: event step's webhook (plan 70; the owner, 8. 12.): for production and UAT, whether Flowyard registered it
     in Jira, and when it is to be set up by hand, the address Jira calls (with the step's token, for an editor) and
     the events to tick in Jira's settings. The state comes from the server, reconciled every 30 s, read again every
     15 s while the window is open; a webhook Flowyard could not remove is forgotten by an editor once removed by
     hand (review of plans 69-73). -->
<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { t } from "../texts.js";
import { api } from "../api.js";
import { copyText } from "./clipboard.js";
import { ensureTokens } from "./webhookTokens.js";

const props = defineProps({
  node: { type: Object, required: true },
  type: { type: Object, required: true },
  workflow: { type: [Number, String], default: null },
  origin: { type: String, default: "" },
  locked: { type: Boolean, default: false },
});
const STATES = { off: "Off: nothing is registered.", waiting: "On: Flowyard registers it within half a minute.",
  unsaved: "On, but its version does not hold this step yet: save the workflow.",
  registered: "Registered in Jira by Flowyard.", manual: "To set up by hand in Jira.",
  refused: "Jira refused it: change the step and save to try again.",
  pending: "Jira did not answer: Flowyard tries again.", removing: "Being removed from Jira." };
const EVERY = 15000;
const LABELS = { production: "Production", uat: "UAT" };
const states = ref({});
const tokens = ref({});
const problem = ref("");
const copied = ref("");

async function load() {
  if (!props.workflow) return;
  problem.value = "";
  try {
    states.value = await api.jiraHooks(props.workflow, props.node.id);
    tokens.value = props.locked ? {} : await ensureTokens(api, props.workflow, props.node.id);
  } catch (error) {
    problem.value = error.message || t("The state of the webhook could not be read.");
  }
}
watch(() => [props.workflow, props.node.id], load, { immediate: true });
// the state as the server's reconcile leaves it, every 15 s while the window is open (the text promises half a minute)
const timer = window.setInterval(async () => {
  try {
    if (props.workflow) states.value = await api.jiraHooks(props.workflow, props.node.id);
  } catch {
    // the next one tries again; the last state stays
  }
}, EVERY);
onBeforeUnmount(() => window.clearInterval(timer));
async function forget(row) {
  try {
    await api.forgetJiraHook(props.workflow, props.node.id, row.environment);
    await load();
  } catch (error) {
    problem.value = error.message || t("The state of the webhook could not be read.");
  }
}

const path = computed(() => String(props.node.params?.path || "").trim().replace(/^\/+|\/+$/g, "").toLowerCase());
function address(environment) {
  const token = tokens.value[environment];
  if (!path.value || !token) return "";
  const base = String(props.origin || "").replace(/\/+$/, "");
  const prefix = environment === "production" ? "webhook" : "webhook-uat";
  return `${base}/${prefix}/${path.value}?token=${encodeURIComponent(token)}`;
}
// Each environment's row: its state, Jira's last refusal and, when it is set up by hand, the address to paste.
const rows = computed(() => Object.entries(LABELS).map(([environment, label]) => {
  const found = states.value[environment] || {};
  const state = found.state || "";
  return {
    environment, label, state,
    problem: found.problem || "",
    address: state === "manual" ? address(environment) : "",
  };
}));
const events = computed(() => {
  const param = props.type.params.find((one) => one.name === "events");
  const chosen = String(props.node.params?.events ?? param?.default ?? "").split(",").map((one) => one.trim());
  const labels = Object.fromEntries((param?.choices || []).map((one) => [one.value, one.label]));
  return chosen.filter(Boolean).map((one) => labels[one] || one).join(", ");
});
async function copy(row, event) {
  await copyText(row.address, event.target.closest(".jira-hook-address")?.querySelector("input"));
  copied.value = row.environment;
}
</script>

<template>
  <section class="jira-hook" data-jira-hook aria-live="polite">
    <h3>{{ t("Webhook in Jira") }}</h3>
    <p v-if="problem" class="settings-problem">{{ problem }}</p>
    <div v-for="row in rows" :key="row.environment" class="jira-hook-row" :data-jira-hook-row="row.environment"
         :data-state="row.state">
      <p class="jira-hook-state"><strong>{{ t(row.label) }}:</strong> {{ t(STATES[row.state] || STATES.off) }}</p>
      <p v-if="row.problem" class="hint">{{ row.problem }}</p>
      <button v-if="row.state === 'removing' && !locked" type="button" class="btn small" :data-forget-jira="row.environment"
              @click="forget(row)">{{ t("Forget") }}</button>
      <template v-if="row.address">
        <span class="jira-hook-address">
          <input :value="row.address" readonly :aria-label="t('The address Jira calls')">
          <button type="button" class="btn small" :data-copy-jira="row.environment" @click="copy(row, $event)">
            {{ copied === row.environment ? t("Copied.") : t("Copy") }}</button>
        </span>
        <p class="hint">{{
          t("In Jira: Settings, System, WebHooks, Create a WebHook. Paste the address and tick: {events}.", { events })
        }}</p>
      </template>
    </div>
  </section>
</template>

<style>
.jira-hook { display: grid; gap: 6px; margin: 12px 0; }
.jira-hook h3 { margin: 0; font-size: 14px; }
.jira-hook-row { display: grid; gap: 4px; }
.jira-hook-state { margin: 0; }
.jira-hook-address { display: flex; gap: 6px; }
.jira-hook-address input { flex: 1; min-width: 0; }
</style>
