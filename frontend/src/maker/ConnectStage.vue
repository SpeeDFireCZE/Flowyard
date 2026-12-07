<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker's stage Where it connects and how it signs in (plan 61; plan 60's Sign-in and Where it may connect in
     one): the hosts for each protocol the step's blocks use, and the kind of credential, each kind with the fields
     whoever uses the step fills in under Credentials. The step never holds a credential. -->
<script setup>
import { computed, ref, watch } from "vue";
import { t } from "../texts.js";
import { BLOCK_PROTOCOL, hostsOf, protocolsOf } from "./draft.js";

const props = defineProps({
  data: { type: Object, required: true },
  kinds: { type: Array, default: () => [] },  // [{kind, label, fields: [labels], http}] (the page, translated)
});
const PROTOCOL_NAMES = { http: "Web addresses (HTTP)", smb: "File shares (SMB)", ftp: "FTP, FTPS and SFTP servers",
  ssh: "SSH servers", sql: "Databases (PostgreSQL, MySQL)", smtp: "Mail servers (SMTP)" };
// The kinds each protocol block connects with (custom_steps/format.py BLOCK_KINDS)
const BLOCK_KINDS = { smb: ["smb"], ftp: ["ftp", "ssh"], ssh: ["ssh"], sql: ["postgres", "mysql"], email: ["smtp"] };

const protocols = computed(() => protocolsOf(props.data));
const typed = ref({});
watch(protocols, () => {
  for (const protocol of protocols.value) {
    if (!(protocol in typed.value)) typed.value[protocol] = (props.data.allowed?.[protocol] || []).join("\n");
  }
}, { immediate: true });

function changed(protocol, text) {
  typed.value[protocol] = text;
  const hosts = hostsOf(text);
  const allowed = { ...(props.data.allowed || {}) };
  if (hosts.length || protocol === "http") allowed[protocol] = hosts;
  else delete allowed[protocol];
  props.data.allowed = allowed;
}

// The kinds the step's blocks need: an http block that signs in any http kind; a protocol block its own.
const needed = computed(() => {
  const uses = new Set((props.data.operations || []).flatMap((one) => (one?.blocks || []).map((block) => block?.use)));
  const kinds = new Set();
  for (const [use, accepted] of Object.entries(BLOCK_KINDS)) if (uses.has(use)) accepted.forEach((one) => kinds.add(one));
  return kinds;
});
// Whether a block of the step connects by another protocol than HTTP.
const OTHER_PROTOCOLS = Object.keys(BLOCK_PROTOCOL).filter((use) => use !== "http");
const usesProtocol = computed(() => (props.data.operations || []).some((operation) => (operation?.blocks || [])
  .some((block) => OTHER_PROTOCOLS.includes(block?.use))));

function fits(kind) {
  return needed.value.size ? needed.value.has(kind.kind) : kind.http;
}

const shown = computed(() => props.kinds.filter((kind) => fits(kind) || kind.kind === props.data.credential?.kind));
// The kind chosen is one the step's blocks cannot sign in with.
const wrongKind = computed(() => {
  if (!props.data.credential) return false;
  const chosen = props.data.credential.kind;
  return !fits({ kind: chosen, http: props.kinds.find((one) => one.kind === chosen)?.http });
});

function choose(kind) {
  if (kind) props.data.credential = { kind };
  else delete props.data.credential;
}
</script>

<template>
  <div class="maker-form" data-maker-connect>
    <section class="maker-group" aria-labelledby="maker-hosts-title" data-maker-hosts>
      <h2 id="maker-hosts-title" class="card-title-text">{{ t("Where it may connect") }}</h2>
      <p class="hint">{{ t("One host a line: api.example.com, or *.example.com for every host under it. No address, port or https:// — the step reaches nothing else, not even by a redirect.") }}</p>
      <div v-for="protocol in protocols" :key="protocol" class="settings-field" :data-maker-hosts-for="protocol">
        <label :for="`maker-hosts-${protocol}`">{{ t(PROTOCOL_NAMES[protocol] || protocol) }}</label>
        <textarea :id="`maker-hosts-${protocol}`" class="code" rows="3" spellcheck="false" :value="typed[protocol]"
                  :aria-describedby="`maker-hosts-${protocol}-hint`" @input="changed(protocol, $event.target.value)" />
        <p :id="`maker-hosts-${protocol}-hint`" class="hint">{{ protocol === "http"
          ? t("The hosts of the addresses its HTTP blocks call, such as api.cloudflare.com.")
          : t("The host of the credential whoever uses the step chooses must be one of these. On the local network also a name or an address, such as nas or 192.168.1.10.") }}</p>
      </div>
      <p v-if="!usesProtocol" class="hint">{{ t("A file share, an SSH or FTP server, a database or a mail server shows here once a block of the step uses it (What it does).") }}</p>
    </section>
    <fieldset class="settings-choices maker-choices" data-maker-sign-in>
      <legend>{{ t("How the step signs in") }}</legend>
      <p class="hint">{{ needed.size ? t("Its blocks connect to a service: choose the kind they sign in with.")
        : t("For a service that wants a token, a key or a password. An HTTP block then sends it where it says Sign in.") }}</p>
      <label v-if="!needed.size" class="maker-choice">
        <input type="radio" name="maker-sign-in" value="" :checked="!data.credential" @change="choose('')">
        <span><strong>{{ t("None") }}</strong><span class="hint">{{ t("The step reaches public addresses only.") }}</span></span>
      </label>
      <label v-for="kind in shown" :key="kind.kind" class="maker-choice" :data-maker-kind="kind.kind">
        <input type="radio" name="maker-sign-in" :value="kind.kind" :checked="data.credential?.kind === kind.kind"
               @change="choose(kind.kind)">
        <span><strong>{{ kind.label }}</strong>
          <span class="hint">{{ t("Whoever uses the step fills in under Credentials: {fields}.", { fields: kind.fields.join(", ") }) }}</span>
          <span v-if="kind.kind === 'akamai'" class="hint">{{ t("Each request of an HTTP block that signs in is signed with EdgeGrid, and goes only to the credential's own host.") }}</span>
        </span>
      </label>
      <p v-if="wrongKind" class="settings-problem" role="alert">{{ t("The blocks of the step cannot sign in with this kind.") }}</p>
    </fieldset>
    <p class="hint">{{ t("A step never holds a credential: whoever uses it chooses one of this kind.") }}</p>
  </div>
</template>
