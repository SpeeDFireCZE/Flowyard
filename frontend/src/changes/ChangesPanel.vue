<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Changes (design of the editor, E6). Two ways (Changes in the bar): how the editor differs from
     the version in production (or UAT). After a refused save, three ways: your changes since the
     version the editor started from, and those of the newer version - Merge then copies yours only.
     UAT against production is a look only. A click on a step shows it on the canvas. After a merge the panel stays as a
     reminder of what a merge does not take over (changes.notTaken). -->
<script setup>
import { nothingIn } from "../changes.js";
import { t } from "../texts.js";

const props = defineProps({
  // {kind: "compare" | "conflict" | "deployed", title, sections: [{kind, found}], found, number, start} or {kind:
  // "merged", title, left, number}
  view: { type: Object, required: true },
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

// What a merge left out, one line each
const NOTE_SHOWN = 80;
function leftOut(left) {
  const lines = left.removed.map((node) => t("Removed: {names}", { names: node.name }));
  const ways = [["edgesAdded", "Connection added: {from} → {to}"], ["edgesRemoved", "Connection removed: {from} → {to}"],
    ["edgesOff", "Connection turned off: {from} → {to}"], ["edgesOn", "Connection turned on: {from} → {to}"]];
  for (const [kind, line] of ways) for (const { from, to } of left[kind]) lines.push(t(line, { from, to }));
  lines.push(...left.packages.map(packageChange));
  for (const note of left.notesRemoved) lines.push(t("Note removed: {text}", { text: note.text.slice(0, NOTE_SHOWN) }));
  for (const note of left.notesLost) lines.push(t("Note of a step that is not there: {text}", { text: note.text }));
  return lines;
}

// A package added, removed or renamed, in words (plan 38)
function packageChange(one) {
  if (one.change === "added") return t("Package added: {name}", { name: one.name });
  if (one.change === "removed") return t("Package removed: {name}", { name: one.name });
  return t("Package renamed: {from} → {to}", { from: one.from, to: one.name });
}

// The connections and the notes, how many of each
const COUNTED = [["edgesAdded", "Connections added: {count}"], ["edgesRemoved", "Connections removed: {count}"],
  ["edgesOff", "Connections turned off: {count}"], ["edgesOn", "Connections turned on: {count}"],
  ["notesAdded", "Notes added: {count}"], ["notesChanged", "Notes changed: {count}"], ["notesRemoved", "Notes removed: {count}"]];
const counted = (found) => COUNTED.filter(([kind]) => found[kind].length);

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
    <p class="store-hint" :class="{ 'changes-conflict': view.kind === 'conflict' }">{{ view.title }}</p>
    <template v-if="view.kind === 'merged'">
      <p class="store-hint">{{ t("Merged: your changes stand beside version {number}. Connect them and save.", { number: view.number }) }}</p>
      <section v-if="!nothingIn(view.left)" class="store-group" data-not-taken>
        <h3>{{ t("What the merge did not take over") }}</h3>
        <p v-for="(line, at) in leftOut(view.left)" :key="at" class="changes-detail">{{ line }}</p>
      </section>
    </template>
    <section v-for="section in view.sections || []" :key="section.kind" class="changes-section">
      <h3 v-if="headings(section).title" class="changes-title">{{ headings(section).title }}</h3>
      <p v-if="nothingIn(section.found)" class="store-hint">{{ t("No changes.") }}</p>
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
          <p v-for="one in change.credentials" :key="`credential-${one.slot}`" class="changes-detail"
             data-changed-credential>{{ slotLabel(change.node, one.slot) }}: {{ credential(one.from) }} → {{ credential(one.to) }}</p>
        </div>
      </div>
      <div v-if="section.found.removed.length" class="store-group">
        <h3>{{ headings(section).removed }}</h3>
        <p v-for="node in section.found.removed" :key="node.id" class="changes-item changes-removed">{{ node.name }}</p>
      </div>
      <p v-for="one in section.found.packages" :key="`package-${one.id}`" class="changes-detail"
         data-changed-packages>{{ packageChange(one) }}</p>
      <p v-for="[kind, line] in counted(section.found)" :key="kind" class="changes-detail">{{
        t(line, { count: section.found[kind].length }) }}</p>
    </section>
    <template v-if="!readOnly && ['compare', 'conflict'].includes(view.kind)">
      <div class="changes-actions">
        <button v-if="!nothingIn(view.found)" type="button" class="btn small primary" data-merge @click="emit('merge')">{{ t("Merge") }}</button>
        <button v-if="view.kind === 'conflict'" type="button" class="btn small danger" data-discard @click="emit('discard')">{{ t("Discard my changes") }}</button>
      </div>
      <p v-if="!nothingIn(view.found)" class="store-hint">{{ t("Merge opens that version with copies of your added and changed steps beside it, for you to connect.") }}</p>
    </template>
  </aside>
</template>
