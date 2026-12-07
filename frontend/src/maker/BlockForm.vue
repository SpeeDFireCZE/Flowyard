<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One block of an operation (plan 60): http (method, address, query and headers as pairs, a JSON body, sign in),
     script (one of the step's scripts) or items (an expression whose list goes out); plan 61: smb and ftp (an
     operation on a file or a folder), ssh (a command), sql (a query), email, and paginate (the block before, page by
     page). Expressions see {{ params.x }} (the fields), {{ json }} (the item), {{ answer }} (what the block before
     gave) and {{ page }}. -->
<script setup>
import { ref } from "vue";
import { t } from "../texts.js";
import { expression } from "./stages.js";

const pageExpression = expression("page");

const props = defineProps({
  block: { type: Object, required: true },
  data: { type: Object, required: true },
  id: { type: String, required: true },
});
const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"];
const FILE_OPERATIONS = [["list", "List a folder"], ["read", "Read a file"], ["write", "Write a file"],
  ["rename", "Rename or move"], ["delete", "Delete"]];
const startText = ref(props.block.start === undefined ? "" : JSON.stringify(props.block.start));
const parametersText = ref(parametersShown(props.block.parameters));

// The query's values as their field shows them: an expression as it is, a list as JSON.
function parametersShown(value) {
  if (value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

// What paginate starts from: a number or JSON, else the text as it is.
function setStart(text) {
  startText.value = text;
  if (!text.trim()) {
    delete props.block.start;
    return;
  }
  try {
    props.block.start = JSON.parse(text);
  } catch {
    props.block.start = text;
  }
}

// The query's parameters: a JSON list, or an expression that gives one.
function setParameters(text) {
  parametersText.value = text;
  if (!text.trim()) {
    delete props.block.parameters;
    return;
  }
  try {
    const found = JSON.parse(text);
    props.block.parameters = Array.isArray(found) ? found : text;
  } catch {
    props.block.parameters = text;
  }
}

// A key the block may leave out: gone when empty.
function setOptional(key, value) {
  if (value === "") delete props.block[key];
  else props.block[key] = value;
}

function setOperation(value) {
  props.block.operation = value;
  if (value !== "rename") delete props.block.new_path;
  if (value !== "write") delete props.block.content;
  else if (props.block.content === undefined) props.block.content = "";
}
const bodyText = ref(props.block.body === undefined ? "" : JSON.stringify(props.block.body, null, 2));
const bodyProblem = ref("");

function setBody(text) {
  bodyText.value = text;
  if (!text.trim()) {
    delete props.block.body;
    bodyProblem.value = "";
    return;
  }
  try {
    props.block.body = JSON.parse(text);
    bodyProblem.value = "";
  } catch {
    bodyProblem.value = t("Not JSON yet: the body is kept as it was.");
  }
}

function pairs(key) {
  return props.block[key] || [];
}

function addPair(key) {
  props.block[key] = [...pairs(key), { name: "", value: "" }];
}

function removePair(key, index) {
  const left = pairs(key).filter((_one, at) => at !== index);
  if (left.length) props.block[key] = left;
  else delete props.block[key];
}
</script>

<template>
  <div v-if="block.use === 'http'" class="maker-block-form">
    <div class="maker-url">
      <div class="settings-field">
        <label :for="`${id}-method`">{{ t("Method") }}</label>
        <select :id="`${id}-method`" v-model="block.method">
          <option v-for="method in METHODS" :key="method" :value="method">{{ method }}</option>
        </select>
      </div>
      <div class="settings-field maker-grow">
        <label :for="`${id}-url`">{{ t("Address") }}</label>
        <input :id="`${id}-url`" v-model="block.url" class="code" spellcheck="false" maxlength="2000">
      </div>
    </div>
    <fieldset v-for="key in ['query', 'headers']" :key="key" class="maker-pairs">
      <legend>{{ key === "query" ? t("Query parameters") : t("Headers") }}</legend>
      <div v-for="(pair, index) in pairs(key)" :key="index" class="settings-row">
        <input v-model="pair.name" class="code" :aria-label="t('Name')" :placeholder="t('Name')" spellcheck="false">
        <input v-model="pair.value" class="code" :aria-label="t('Value')" :placeholder="t('Value')" spellcheck="false">
        <button type="button" class="btn small ghost" :aria-label="t('Remove')" @click="removePair(key, index)">✕</button>
      </div>
      <button type="button" class="btn small" @click="addPair(key)">{{ key === "query" ? t("Add a parameter") : t("Add a header") }}</button>
    </fieldset>
    <div v-if="block.method !== 'GET' && block.method !== 'HEAD'" class="settings-field">
      <label :for="`${id}-body`">{{ t("Body (JSON)") }}</label>
      <textarea :id="`${id}-body`" class="code" rows="5" spellcheck="false" :value="bodyText"
                @input="setBody($event.target.value)" />
      <p v-if="bodyProblem" class="settings-problem" role="alert">{{ bodyProblem }}</p>
    </div>
    <label v-if="data.credential" class="check-line">
      <input v-model="block.sign_in" type="checkbox">{{ t("Sign in with the credential of the step") }}</label>
  </div>
  <div v-else-if="block.use === 'script'" class="settings-field">
    <label :for="`${id}-script`">{{ t("Script") }}</label>
    <select :id="`${id}-script`" v-model="block.name">
      <option v-for="name in Object.keys(data.scripts || {})" :key="name" :value="name">{{ name }}</option>
    </select>
  </div>
  <div v-else-if="block.use === 'smb' || block.use === 'ftp'" class="maker-block-form">
    <div class="maker-url">
      <div class="settings-field">
        <label :for="`${id}-operation`">{{ t("What it does") }}</label>
        <select :id="`${id}-operation`" :value="block.operation" @change="setOperation($event.target.value)">
          <option v-for="one in FILE_OPERATIONS" :key="one[0]" :value="one[0]">{{ t(one[1]) }}</option>
        </select>
      </div>
      <div class="settings-field maker-grow">
        <label :for="`${id}-path`">{{ block.operation === "list" ? t("Folder") : t("File") }}</label>
        <input :id="`${id}-path`" v-model="block.path" class="code" spellcheck="false" maxlength="2000">
      </div>
    </div>
    <p class="hint">{{ block.use === "smb" ? t("A path in the share of the credential, such as reports/2026.")
      : t("A path on the server, such as /in/orders.csv.") }} {{ t("The answer of Read: name, size and the text (base64 for a file that is no text).") }}</p>
    <div v-if="block.operation === 'rename'" class="settings-field">
      <label :for="`${id}-new-path`">{{ t("New path") }}</label>
      <input :id="`${id}-new-path`" v-model="block.new_path" class="code" spellcheck="false" maxlength="2000">
    </div>
    <div v-if="block.operation === 'write'" class="settings-field">
      <label :for="`${id}-content`">{{ t("What the file holds") }}</label>
      <textarea :id="`${id}-content`" v-model="block.content" class="code" rows="4" spellcheck="false" />
      <p class="hint">{{ t("Text, or an expression, such as the answer of a block before.") }}</p>
    </div>
  </div>
  <div v-else-if="block.use === 'ssh'" class="settings-field">
    <label :for="`${id}-command`">{{ t("Command") }}</label>
    <textarea :id="`${id}-command`" v-model="block.command" class="code" rows="3" spellcheck="false" />
    <p class="hint">{{ t("Runs on the server of the credential. The answer: exit_code, stdout and stderr.") }}</p>
    <p class="hint">{{ t("A value from an item goes into the command as it is: put each through the filter shell_quote, never bare.") }}</p>
  </div>
  <div v-else-if="block.use === 'sql'" class="maker-block-form">
    <div class="settings-field">
      <label :for="`${id}-query`">{{ t("Query") }}</label>
      <textarea :id="`${id}-query`" v-model="block.query" class="code" rows="4" spellcheck="false" />
      <p class="hint">{{ t("With %s where a value goes (PostgreSQL and MySQL alike), never the value itself. The answer: its rows.") }}</p>
    </div>
    <div class="settings-field">
      <label :for="`${id}-parameters`">{{ t("Values of the query") }}</label>
      <input :id="`${id}-parameters`" class="code" spellcheck="false" :value="parametersText"
             @input="setParameters($event.target.value)">
      <p class="hint">{{ t("A JSON list in their order, such as [1, 2], or an expression that gives one.") }}</p>
    </div>
  </div>
  <div v-else-if="block.use === 'email'" class="maker-block-form">
    <div class="maker-two">
      <div v-for="key in ['to', 'cc', 'bcc']" :key="key" class="settings-field">
        <label :for="`${id}-${key}`">{{ { to: t("To#of an email"), cc: t("Copy#of an email"), bcc: t("Blind copy") }[key] }}</label>
        <input :id="`${id}-${key}`" class="code" spellcheck="false" :value="block[key] || ''"
               @input="key === 'to' ? (block.to = $event.target.value) : setOptional(key, $event.target.value)">
      </div>
    </div>
    <div class="settings-field">
      <label :for="`${id}-subject`">{{ t("Subject") }}</label>
      <input :id="`${id}-subject`" :value="block.subject || ''" @input="setOptional('subject', $event.target.value)">
    </div>
    <div class="settings-field">
      <label :for="`${id}-text`">{{ t("Text") }}</label>
      <textarea :id="`${id}-text`" rows="4" :value="block.text || ''" @input="setOptional('text', $event.target.value)" />
    </div>
    <div class="settings-field">
      <label :for="`${id}-html`">{{ t("HTML") }}</label>
      <textarea :id="`${id}-html`" class="code" rows="3" spellcheck="false" :value="block.html || ''"
                @input="setOptional('html', $event.target.value)" />
      <p class="hint">{{ t("Addresses separated by commas. Sent from the address of the credential.") }}</p>
    </div>
  </div>
  <div v-else-if="block.use === 'paginate'" class="maker-block-form">
    <p class="hint">{{ t("Runs the block before it again for each next page. In that block, the page is {page}.", { page: pageExpression }) }}</p>
    <div class="maker-two">
      <div class="settings-field">
        <label :for="`${id}-start`">{{ t("First page") }}</label>
        <input :id="`${id}-start`" class="code" spellcheck="false" :value="startText" @input="setStart($event.target.value)">
      </div>
      <div class="settings-field">
        <label :for="`${id}-max`">{{ t("Pages at most") }}</label>
        <input :id="`${id}-max`" type="number" min="1" max="100" :value="block.max"
               @input="block.max = Number($event.target.value) || 1">
      </div>
    </div>
    <div class="settings-field">
      <label :for="`${id}-more`">{{ t("Next page") }}</label>
      <input :id="`${id}-more`" v-model="block.more" class="code" spellcheck="false" maxlength="2000">
      <p class="hint">{{ t("An expression, or the name of a script, giving the next page from the answer; nothing when there is no next page.") }}</p>
    </div>
    <div class="settings-field">
      <label :for="`${id}-collect`">{{ t("What each page adds") }}</label>
      <input :id="`${id}-collect`" v-model="block.collect" class="code" spellcheck="false" maxlength="2000">
      <p class="hint">{{ t("Such as the list of the answer's body. The answer after paginate is all of them in one list.") }}</p>
    </div>
  </div>
  <div v-else class="settings-field">
    <label :for="`${id}-from`">{{ t("Items from") }}</label>
    <input :id="`${id}-from`" v-model="block.from" class="code" spellcheck="false" maxlength="2000">
    <p class="hint">{{ t("A list of objects, or one: each goes out as an item.") }}</p>
  </div>
</template>
