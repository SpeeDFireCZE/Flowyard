<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One block of an operation (plan 60): http (method, address, query and headers as pairs, a JSON body, sign in),
     script (one of the step's scripts) or items (an expression whose list goes out); plan 61: smb and ftp (an
     operation on a file or a folder), ssh (a command), sql (a query), email, and paginate (the block before, page by
     page). Expressions see {{ params.x }} (the fields), {{ json }} (the item), {{ answer }} (what the block before
     gave) and {{ page }}. -->
<script setup>
import { ref } from "vue";
import { t } from "../texts.js";
import JsonText from "./JsonText.vue";
import PairsField from "./PairsField.vue";
import { meantBy } from "./draft.js";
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
// A key the block may leave out: gone without a value.
function put(key, value) {
  if (value === undefined) delete props.block[key];
  else props.block[key] = value;
}

// What paginate starts from: a number or JSON, else a text.
const startText = ref(props.block.start === undefined ? "" : JSON.stringify(props.block.start));
function setStart(text) {
  startText.value = text;
  put("start", meantBy(text));
}

// The query's parameters: a JSON list, or an expression that gives one, shown as it is.
const { parameters = "" } = props.block;
const parametersText = ref(typeof parameters === "string" ? parameters : JSON.stringify(parameters));
function setParameters(text) {
  parametersText.value = text;
  const found = meantBy(text);
  put("parameters", found === undefined || Array.isArray(found) ? found : text);
}

function setOperation(value) {
  props.block.operation = value;
  if (value !== "rename") delete props.block.new_path;
  if (value !== "write") delete props.block.content;
  else if (props.block.content === undefined) props.block.content = "";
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
    <PairsField :pairs="block.query || []" :legend="t('Query parameters')" :add="t('Add a parameter')"
                @change="(pairs) => put('query', pairs.length ? pairs : undefined)" />
    <PairsField :pairs="block.headers || []" :legend="t('Headers')" :add="t('Add a header')"
                @change="(pairs) => put('headers', pairs.length ? pairs : undefined)" />
    <div v-if="block.method !== 'GET' && block.method !== 'HEAD'" class="settings-field">
      <label :for="`${id}-body`">{{ t("Body (JSON)") }}</label>
      <JsonText :id="`${id}-body`" :rows="5" :value="block.body" @change="(value) => put('body', value)" />
    </div>
    <label v-if="data.credential" class="check-line">
      <input v-model="block.sign_in" type="checkbox">{{ t("Sign in with the credential of the step") }}</label>
  </div>
  <div v-else-if="block.use === 'script'" class="settings-field">
    <label :for="`${id}-script`">{{ t("Script") }}</label>
    <select :id="`${id}-script`" v-model="block.name">
      <option v-for="name in Object.keys(data.scripts)" :key="name" :value="name">{{ name }}</option>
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
               @input="put(key, $event.target.value || (key === 'to' ? '' : undefined))">
      </div>
    </div>
    <div class="settings-field">
      <label :for="`${id}-subject`">{{ t("Subject") }}</label>
      <input :id="`${id}-subject`" :value="block.subject || ''" @input="put('subject', $event.target.value || undefined)">
    </div>
    <div class="settings-field">
      <label :for="`${id}-text`">{{ t("Text") }}</label>
      <textarea :id="`${id}-text`" rows="4" :value="block.text || ''" @input="put('text', $event.target.value || undefined)" />
    </div>
    <div class="settings-field">
      <label :for="`${id}-html`">{{ t("HTML") }}</label>
      <textarea :id="`${id}-html`" class="code" rows="3" spellcheck="false" :value="block.html || ''"
                @input="put('html', $event.target.value || undefined)" />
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
