// SPDX-License-Identifier: AGPL-3.0-or-later
// A list a field of the window offers, read from the server when the field is shown: null until it came. One that did not
// come is `failed` (Unlisted says so and asks again), never an empty one.
import { onMounted, ref } from "vue";

export function useList(ask) {
  const list = ref(null);
  const failed = ref(false);
  async function load() {
    const found = await ask().catch(() => null);
    failed.value = !found;
    if (found) list.value = found.choices;
  }
  onMounted(load);
  return { list, failed, load };
}
