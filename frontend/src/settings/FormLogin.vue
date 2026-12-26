<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The name and password a Form start asks for (plan 29): an editor sets them here (kept hashed on the server,
     outside the definition); once set, "Password set" with Change; one who only reads sees that it asks for them. A
     password that is not taken says why and stays typed (audit of 24. 12. 2026: it was thrown away without a word, and
     the old one went on opening the form). -->
<script setup>
import { onMounted, ref } from "vue";
import { whyRefused } from "../saving.js";
import { t } from "../texts.js";
import { api } from "../api.js";

const props = defineProps({
  node: { type: Object, required: true },
  workflow: { type: String, required: true },
  locked: { type: Boolean, default: false },
});
const username = ref("");
const password = ref("");
const passwordSet = ref(false);
const changing = ref(false);
const problem = ref("");
const saved = ref(false);

onMounted(async () => {
  if (props.locked) return;
  try {
    const found = await api.formLogin(props.workflow, props.node.id);
    username.value ||= found.username; // not over a name typed meanwhile
    passwordSet.value = found.password_set;
  } catch {
    problem.value = t("The name and password could not be read.");
  }
});

async function save() {
  problem.value = "";
  saved.value = false;
  const { status, body } = await api.saveFormLogin(props.workflow, props.node.id,
    { username: username.value, password: password.value });
  if (status !== 200) {
    problem.value = whyRefused(status, body);
    return;
  }
  username.value = body.username;
  passwordSet.value = body.password_set;
  password.value = "";
  changing.value = false;
  saved.value = true;
}
</script>

<template>
  <section class="settings-addresses" data-form-login>
    <h3 class="settings-addresses-title">{{ t("Name and password of the form") }}</h3>
    <p v-if="locked" class="settings-note">{{ t("Asks for a name and password.") }}</p>
    <template v-else-if="passwordSet && !changing">
      <p class="settings-note" data-form-login-set>{{ t("Name {name}; the password is set.", { name: username }) }}</p>
      <button type="button" class="btn small" data-form-login-change @click="changing = true; saved = false">
        {{ t("Change") }}</button>
      <p v-if="saved" class="hint" role="status">{{ t("Saved. The forms signed in with the old password ask again.") }}</p>
    </template>
    <form v-else class="settings-form-login" @submit.prevent="save">
      <label class="field-label" for="form-login-name">{{ t("Name") }}</label>
      <input id="form-login-name" v-model="username" autocomplete="off" spellcheck="false">
      <label class="field-label" for="form-login-password">{{ t("Password") }}</label>
      <input id="form-login-password" v-model="password" type="password" autocomplete="new-password">
      <button type="submit" class="btn small" data-form-login-save>{{ t("Save") }}</button>
    </form>
    <p v-if="problem" class="settings-problem" role="alert">{{ problem }}</p>
  </section>
</template>
