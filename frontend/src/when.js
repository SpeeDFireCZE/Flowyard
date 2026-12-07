// SPDX-License-Identifier: AGPL-3.0-or-later
// A moment as the page's language writes it (empty for none): a saved version, a conflict, a look at a mailbox.
export function when(stamp) {
  return stamp ? new Date(stamp).toLocaleString(globalThis.document?.documentElement.lang || undefined) : "";
}
