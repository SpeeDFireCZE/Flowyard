<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker's Operations (plan 60): each a name, a label, the fields it shows and its blocks in order (added,
     moved, removed), and the step's scripts: small pieces of JavaScript run in the Code step's sandbox, with answer,
     params and json, giving the next answer. -->
<script setup>
import { ref } from "vue";
import { t } from "../texts.js";
import BlockForm from "./BlockForm.vue";
import { NAME, addBlock, addOperation, addScript, blockKey, moveItem, removeOperation, renameScript } from "./draft.js";

const props = defineProps({ data: { type: Object, required: true } });
// The kinds of block, what each is called and does (plan 61: the protocols and paginate)
const USES = [["http", "HTTP request", "Calls an address on the web."],
  ["items", "Items", "Says what goes out of the step."],
  ["script", "Script", "Runs a piece of JavaScript of the step."],
  ["paginate", "Pages", "Runs the block before it again for each next page."],
  ["smb", "File share (SMB)", "Lists, reads, writes, renames or deletes files on a share."],
  ["ftp", "FTP or SFTP", "The same on an FTP, FTPS or SFTP server."],
  ["ssh", "SSH command", "Runs a command on a server."],
  ["sql", "Database query", "Asks PostgreSQL or MySQL."],
  ["email", "Email", "Sends an email."]];
const useOf = (use) => USES.find((one) => one[0] === use);
const adding = ref({});
const badScript = ref("");

function toggleField(operation, name, on) {
  operation.fields = on ? [...operation.fields, name] : operation.fields.filter((one) => one !== name);
}

function rename(from, to) {
  const name = to.trim();
  badScript.value = NAME.test(name) && renameScript(props.data, from, name) ? "" : from;
}

function removeScript(name) {
  const scripts = { ...props.data.scripts };
  delete scripts[name];
  props.data.scripts = scripts;
}

function used(name) {
  return props.data.operations.some((one) => one.blocks.some((block) => block.use === "script" && block.name === name));
}
</script>

<template>
  <div class="maker-list" data-maker-operations>
    <article v-for="(operation, at) in data.operations" :key="at" class="maker-item" :data-maker-operation="operation.name">
      <div class="maker-item-head">
        <strong>{{ operation.label || operation.name }}</strong>
        <span class="maker-item-tools">
          <button type="button" class="btn small ghost danger" :disabled="data.operations.length === 1"
                  :aria-label="t('Remove {name}', { name: operation.label || operation.name })"
                  @click="removeOperation(data, at)">✕</button>
        </span>
      </div>
      <div class="maker-two">
        <div class="settings-field">
          <label :for="`op-label-${at}`">{{ t("Label") }}</label>
          <input :id="`op-label-${at}`" v-model="operation.label" maxlength="60" :aria-describedby="`op-label-${at}-hint`">
          <p :id="`op-label-${at}-hint`" class="hint">{{ t("What the step's window offers under Operation, such as Purge the cache.") }}</p>
        </div>
        <div class="settings-field">
          <label :for="`op-name-${at}`">{{ t("Name") }}</label>
          <input :id="`op-name-${at}`" v-model="operation.name" class="code" maxlength="40" spellcheck="false"
                 :aria-describedby="`op-name-${at}-hint`">
          <p :id="`op-name-${at}-hint`" class="hint">{{ t("Small letters, digits and _; kept in the workflows that use it.") }}</p>
        </div>
      </div>
      <fieldset v-if="data.fields.length" class="settings-choices">
        <legend>{{ t("Fields it shows") }}</legend>
        <label v-for="field in data.fields" :key="field.name" class="check-line">
          <input type="checkbox" :checked="operation.fields.includes(field.name)"
                 @change="toggleField(operation, field.name, $event.target.checked)">{{ field.label || field.name }}</label>
      </fieldset>
      <ol class="maker-blocks">
        <li v-for="(block, index) in operation.blocks" :key="blockKey(block)" class="maker-block" :data-maker-block="block.use">
          <div class="maker-item-head">
            <span class="maker-block-number">{{ index + 1 }}</span>
            <strong>{{ t(useOf(block.use)?.[1] || block.use) }}</strong>
            <span class="hint maker-block-says">{{ useOf(block.use) ? t(useOf(block.use)[2]) : "" }}</span>
            <span class="maker-item-tools">
              <button type="button" class="btn small ghost" :disabled="index === 0" :aria-label="t('Move up')"
                      @click="moveItem(operation.blocks, index, -1)">↑</button>
              <button type="button" class="btn small ghost" :disabled="index === operation.blocks.length - 1"
                      :aria-label="t('Move down')" @click="moveItem(operation.blocks, index, 1)">↓</button>
              <button type="button" class="btn small ghost danger" :aria-label="t('Remove the block {number}', { number: index + 1 })"
                      @click="operation.blocks.splice(index, 1)">✕</button>
            </span>
          </div>
          <BlockForm :block="block" :data="data" :id="`op-${at}-block-${index}`" />
        </li>
      </ol>
      <p v-if="!operation.blocks.length" class="hint">{{ t("No block yet: an operation does what its blocks do, in order.") }}</p>
      <div class="maker-add">
        <label :for="`op-add-${at}`" class="sr-only">{{ t("Kind of the new block") }}</label>
        <select :id="`op-add-${at}`" :value="adding[at] || 'http'" @change="adding[at] = $event.target.value">
          <option v-for="one in USES" :key="one[0]" :value="one[0]"
                  :disabled="one[0] === 'paginate' && !['http', 'smb', 'ftp', 'ssh', 'sql'].includes(operation.blocks.at(-1)?.use)">{{ t(one[1]) }} — {{ t(one[2]) }}</option>
        </select>
        <button type="button" class="btn" data-maker-add-block @click="addBlock(data, operation, adding[at] || 'http')">
          {{ t("Add a block") }}</button>
      </div>
    </article>
    <div class="maker-add">
      <button type="button" class="btn" data-maker-add-operation @click="addOperation(data)">{{ t("Add an operation") }}</button>
    </div>
    <section class="maker-scripts" aria-labelledby="maker-scripts-title">
      <h2 id="maker-scripts-title" class="card-title-text">{{ t("Scripts") }}</h2>
      <p class="hint">{{ t("JavaScript in a sandbox: it gets answer, params and json and returns the next answer. No network, no files.") }}</p>
      <article v-for="(code, name) in data.scripts" :key="name" class="maker-item" :data-maker-script="name">
        <div class="maker-two">
          <div class="settings-field">
            <label :for="`script-name-${name}`">{{ t("Name") }}</label>
            <input :id="`script-name-${name}`" class="code" :value="name" maxlength="40" spellcheck="false"
                   @change="rename(name, $event.target.value)">
            <p v-if="badScript === name" class="settings-problem" role="alert">{{ t("Small letters, digits and _, starting with a letter, and no other script of that name.") }}</p>
          </div>
          <div class="maker-item-tools">
            <button type="button" class="btn small ghost danger" :disabled="used(name)"
                    :title="used(name) ? t('A block runs it') : ''" @click="removeScript(name)">{{ t("Remove") }}</button>
          </div>
        </div>
        <label :for="`script-code-${name}`" class="sr-only">{{ t("Code of {name}", { name }) }}</label>
        <textarea :id="`script-code-${name}`" class="code" rows="8" spellcheck="false" :value="code"
                  @input="data.scripts[name] = $event.target.value" />
      </article>
      <button type="button" class="btn" @click="addScript(data)">{{ t("Add a script") }}</button>
    </section>
  </div>
</template>
