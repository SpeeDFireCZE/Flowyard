// SPDX-License-Identifier: AGPL-3.0-or-later
// Copy of an address or a token in a step's window: with no clipboard (an address without HTTPS) its field is
// selected to copy by hand.
export async function copyText(text, field) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    field?.select();
    document.execCommand?.("copy");
  }
}
