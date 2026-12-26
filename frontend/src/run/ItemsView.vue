<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The items of a step's input or of one of its outputs (design of runs, B7, B12; plan 16, Task 2):
     as the schema (every field with its type and a sample), a table (a column for each field of the
     first items) or JSON - the first 100 items, and how many more; the choice is every window's
     (itemsView.js). How many there were and how many were kept; each item's files with Download
     and, for a picture, a preview. -->
<script setup>
import { computed } from "vue";
import { t, tn } from "../texts.js";
import { itemsView as view } from "./itemsView.js";
import { FIELD_TYPE, MOST_ITEMS, expressionOf, schemaOf, tableOf } from "./schema.js";
import { seen } from "./seen.js";

const props = defineProps({
  title: { type: String, default: "" }, // none in the step window, whose part says it
  items: { type: Array, default: () => [] },
  count: { type: Number, default: 0 },
  shown: { type: Number, default: 0 },
  files: { type: Function, required: true }, // the address of a run's file by its id ("": none)
  // The schema's fields go into a parameter (plan 18, Task 10): dragged, or by Insert; `source` is
  // the earlier step they come from (null: this step's input).
  insertable: { type: Boolean, default: false },
  source: { type: String, default: null },
});
const emit = defineEmits(["insert"]);
function drag(event, field) {
  event.dataTransfer.setData("text/plain", expressionOf(field, props.source));
  // a field of this step's input, not through a list: a field that names one writes its plain name (plan 65)
  if (!props.source && !field.path.includes("[]")) event.dataTransfer.setData(FIELD_TYPE, field.path);
  event.dataTransfer.effectAllowed = "copy";
}
const PREVIEW = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const table = computed(() => tableOf(props.items));
const schema = computed(() => (view.value === "schema" ? schemaOf(props.items) : []));
const TYPES = { text: "text#a type", number: "number#a type", "yes/no": "yes/no#a type", list: "list#a type",
  object: "object#a type", empty: "empty#a type" };
const VIEWS = [["schema", "Schema"], ["table", "Table"], ["json", "JSON"]];

function sizeText(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function filesOf(item) {
  return Object.entries(item.binary || {}).map(([key, ref]) => {
    const href = props.files(ref.id);
    return { key, ...ref, href, preview: href && PREVIEW.includes(ref.mime) ? `${href}?inline=1` : null };
  });
}
</script>

<template>
  <section class="items-view">
    <div class="items-head">
      <h3 v-if="title">{{ title }}</h3>
      <span class="items-count">{{ t("Items: {count}", { count }) }}<template v-if="shown < count"> · {{ t("{shown} of {count} shown", { shown, count }) }}</template></span>
      <span v-if="items.length" class="items-switch" role="group" :aria-label="t('Show as')">
        <button v-for="[key, label] in VIEWS" :key="key" type="button" class="btn small" :class="{ primary: view === key }"
                :aria-pressed="view === key" :data-items-view="key" @click="view = key">{{ t(label) }}</button>
      </span>
    </div>
    <p v-if="!count" class="settings-note">{{ t("Nothing came here.") }}</p>
    <p v-else-if="!items.length" class="settings-note">{{ t("The items were larger than what a run keeps.") }}</p>
    <ul v-else-if="view === 'schema'" class="items-schema">
      <li v-for="field in schema" :key="field.id" :style="{ paddingLeft: `${field.depth * 16}px` }"
          :draggable="insertable ? 'true' : null" :data-field-path="field.path" @dragstart="insertable && drag($event, field)">
        <span class="items-schema-name">{{ seen(field.name) }}</span>
        <button v-if="insertable" type="button" class="btn small ghost items-insert" :data-insert="field.path"
                :aria-label="`${t('Insert')} ${field.path}`" @mousedown.prevent
                @click="emit('insert', expressionOf(field, source))">{{ t("Insert") }}</button>
        <span class="items-schema-type">{{ t(TYPES[field.type]) }}</span>
        <span class="items-schema-sample">{{ seen(field.sample) }}</span>
      </li>
      <li v-if="!schema.length" class="settings-note">{{ t("The items have no fields.") }}</li>
    </ul>
    <div v-else-if="view === 'table' && table.columns.length" class="items-table-wrap">
      <table class="items-table">
        <thead><tr><th scope="col">#</th><th v-for="column in table.columns" :key="column" scope="col">{{ seen(column) }}</th></tr></thead>
        <tbody>
          <tr v-for="row in table.rows" :key="row[0]">
            <td v-for="(value, index) in row" :key="index">{{ seen(value) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <template v-else>
      <pre v-for="(item, index) in items.slice(0, MOST_ITEMS)" :key="index" class="items-json">{{ seen(JSON.stringify(item.json, null, 2)) }}</pre>
    </template>
    <p v-if="items.length && view !== 'schema' && table.more" class="settings-note items-more">{{ tn("{count} more item", table.more) }}</p>
    <template v-for="(item, index) in items.slice(0, MOST_ITEMS)" :key="`files-${index}`">
      <div v-for="file in filesOf(item)" :key="file.id" class="items-file">
        <img v-if="file.preview" :src="file.preview" :alt="seen(file.name)" class="items-preview" loading="lazy">
        <span>{{ file.key }}: {{ seen(file.name) }} <span class="settings-note">({{ file.mime }}, {{ sizeText(file.size) }})</span></span>
        <a v-if="file.href" class="btn small" :href="file.href" download>{{ t("Download") }}</a>
      </div>
    </template>
  </section>
</template>
