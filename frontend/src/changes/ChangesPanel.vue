<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Changes (design of the editor, E6). Two ways (Changes in the bar): how the editor differs from
     the version in production (or UAT). After a refused save, three ways: your changes since the
     version the editor started from, and those of the newer version - Merge then copies yours only.
     A click on a step shows it on the canvas. After a merge the panel stays as a reminder of your
     removals, which a merge does not take over. -->
<script setup>
import { t } from "../texts.js";

const props = defineProps({
  view: { type: Object, required: true }, // {title, sections: [{kind, found}], conflict, number, start} or {merged, removed}
  types: { type: Object, default: () => ({}) },
  readOnly: { type: Boolean, default: false },
  packageNames: { type: Object, default: () => ({}) },  // {package id: name} of both sides (plan 38)
});
const emit = defineEmits(["show", "merge", "discard", "close"]);
function shown(value) {
  if (value === null || value === undefined || value === "") return "—";
  return typeof value === "string" ? value : JSON.stringify(value);
}

// A setting by its label in the reader's language (review of plan 09, M5).
function label(node, name) {
  return props.types[node.type]?.params.find((param) => param.name === name)?.label ?? name;
}

// A slot of a step's credentials by its label, and a credential by its name (or its id when the person may not
// use it; none is a dash): TODO, Changes left a step's credentials out.
function slotLabel(node, name) {
  return props.types[node.type]?.credentials?.find((slot) => slot.name === name)?.label ?? name;
}
function credential(id) {
  if (id === null || id === undefined) return "—";
  return props.view.credentialNames?.[id] ?? t("Credential (id {id})", { id });
}

function empty(found) {
  return !found.added.length && !found.removed.length && !found.changed.length && !found.edgesAdded.length
    && !found.edgesRemoved.length && !found.edgesOff.length && !found.edgesOn.length && !found.packages?.length
    && !found.notesAdded?.length && !found.notesChanged?.length && !found.notesRemoved?.length;
}

// A package added, removed or renamed, in words (plan 38)
function packageChange(one) {
  if (one.change === "added") return t("Package added: {name}", { name: one.name });
  if (one.change === "removed") return t("Package removed: {name}", { name: one.name });
  return t("Package renamed: {from} → {to}", { from: one.from, to: one.name });
}

// A package by its id, as the definition shown names it (plan 38)
function packageName(id) {
  if (!id) return t("No package");
  return props.packageNames[id] ?? id;
}

function headings(section) {
  if (section.kind === "compare") {
    return { title: "", added: t("Only in the editor"), changed: t("Different"),
      removed: t("Only in version {number}", { number: props.view.number }) };
  }
  if (section.kind === "deployed") {  // UAT against production (plan 30)
    return { title: "", added: t("Only in UAT (version {number})", { number: props.view.uat }), changed: t("Different"),
      removed: t("Only in production (version {number})", { number: props.view.number }) };
  }
  if (section.kind === "mine") {
    return { title: t("Your changes since version {number}", { number: props.view.start }), added: t("You added"),
      changed: t("You changed"), removed: t("You removed") };
  }
  return { title: t("In version {number}", { number: props.view.number }), added: t("Added"), changed: t("Changed"),
    removed: t("Removed") };
}
</script>

<template>
  <aside class="store changes" tabindex="-1" :aria-label="t('Changes')" @keydown.esc="emit('close')">
    <div class="store-head">
      <h2>{{ t("Changes") }}</h2>
      <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="emit('close')">×</button>
    </div>
    <p class="store-hint" :class="{ 'changes-conflict': view.conflict }">{{ view.title }}</p>
    <template v-if="view.merged">
      <p class="store-hint">{{ t("Merged: your changes stand beside version {number}. Connect them and save.", { number: view.number }) }}</p>
      <section v-if="view.removed.length || view.edgesOff || view.edgesOn" class="store-group">
        <h3>{{ t("What the merge did not take over") }}</h3>
        <p v-for="node in view.removed" :key="node.id" class="changes-item changes-removed">{{ node.name }}</p>
        <p v-if="view.edgesOff" class="changes-detail">{{ t("Connections turned off: {count}", { count: view.edgesOff }) }}</p>
        <p v-if="view.edgesOn" class="changes-detail">{{ t("Connections turned on: {count}", { count: view.edgesOn }) }}</p>
      </section>
    </template>
    <section v-for="section in view.sections || []" :key="section.kind" class="changes-section">
      <h3 v-if="headings(section).title" class="changes-title">{{ headings(section).title }}</h3>
      <p v-if="empty(section.found)" class="store-hint">{{ t("No changes.") }}</p>
      <div v-if="section.found.added.length" class="store-group">
        <h3>{{ headings(section).added }}</h3>
        <button v-for="node in section.found.added" :key="node.id" type="button" class="changes-item changes-added"
                @click="emit('show', node.id)">{{ node.name }}</button>
      </div>
      <div v-if="section.found.changed.length" class="store-group">
        <h3>{{ headings(section).changed }}</h3>
        <div v-for="change in section.found.changed" :key="change.node.id">
          <button type="button" class="changes-item changes-changed" @click="emit('show', change.node.id)">{{ change.node.name }}</button>
          <p v-if="change.renamed" class="changes-detail">{{ t("Name") }}: {{ change.renamed.from }} → {{ change.renamed.to }}</p>
          <p v-for="param in change.params" :key="param.name" class="changes-detail">{{ label(change.node, param.name) }}: {{ shown(param.from) }} → {{ shown(param.to) }}</p>
          <p v-if="change.switched" class="changes-detail" data-changed-switch>
            {{ change.switched === "off" ? t("Turned off") : t("Turned on") }}</p>
          <p v-if="change.packaged" class="changes-detail" data-changed-package>
            {{ t("Package") }}: {{ packageName(change.packaged.from) }} → {{ packageName(change.packaged.to) }}</p>
          <p v-for="one in change.credentials || []" :key="`credential-${one.slot}`" class="changes-detail"
             data-changed-credential>{{ slotLabel(change.node, one.slot) }}: {{ credential(one.from) }} → {{ credential(one.to) }}</p>
        </div>
      </div>
      <div v-if="section.found.removed.length" class="store-group">
        <h3>{{ headings(section).removed }}</h3>
        <p v-for="node in section.found.removed" :key="node.id" class="changes-item changes-removed">{{ node.name }}</p>
      </div>
      <p v-for="one in section.found.packages || []" :key="`package-${one.id}`" class="changes-detail"
         data-changed-packages>{{ packageChange(one) }}</p>
      <p v-if="section.found.edgesAdded.length" class="changes-detail">{{ t("Connections added: {count}", { count: section.found.edgesAdded.length }) }}</p>
      <p v-if="section.found.edgesRemoved.length" class="changes-detail">{{ t("Connections removed: {count}", { count: section.found.edgesRemoved.length }) }}</p>
      <p v-if="section.found.edgesOff.length" class="changes-detail">{{ t("Connections turned off: {count}", { count: section.found.edgesOff.length }) }}</p>
      <p v-if="section.found.edgesOn.length" class="changes-detail">{{ t("Connections turned on: {count}", { count: section.found.edgesOn.length }) }}</p>
      <p v-if="section.found.notesAdded?.length" class="changes-detail" data-changed-notes>{{ t("Notes added: {count}", { count: section.found.notesAdded.length }) }}</p>
      <p v-if="section.found.notesChanged?.length" class="changes-detail" data-changed-notes>{{ t("Notes changed: {count}", { count: section.found.notesChanged.length }) }}</p>
      <p v-if="section.found.notesRemoved?.length" class="changes-detail" data-changed-notes>{{ t("Notes removed: {count}", { count: section.found.notesRemoved.length }) }}</p>
    </section>
    <div v-if="!readOnly && !view.merged" class="changes-actions">
      <button v-if="!empty(view.found)" type="button" class="btn small primary" data-merge @click="emit('merge')">{{ t("Merge") }}</button>
      <button v-if="view.conflict" type="button" class="btn small danger" data-discard @click="emit('discard')">{{ t("Discard my changes") }}</button>
    </div>
    <p v-if="!readOnly && !view.merged && !empty(view.found)" class="store-hint">{{ t("Merge opens that version with copies of your added and changed steps beside it, for you to connect.") }}</p>
  </aside>
</template>
