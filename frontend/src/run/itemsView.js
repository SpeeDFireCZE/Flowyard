// SPDX-License-Identifier: AGPL-3.0-or-later
// The view of items every window shares (plan 16, Task 2): schema, table or JSON, kept in the browser.
import { ref, watch } from "vue";

const KEY = "flowyard.items-view";
const VIEWS = ["schema", "table", "json"];

function stored() {
  try {
    const value = localStorage.getItem(KEY);
    return VIEWS.includes(value) ? value : "table";
  } catch {
    return "table";
  }
}

export const itemsView = ref(stored());

watch(itemsView, (value) => {
  try {
    localStorage.setItem(KEY, value);
  } catch {
    // a browser that keeps nothing: the choice lasts for this page
  }
});
