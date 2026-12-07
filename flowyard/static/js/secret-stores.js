// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings → Secret stores (plan 24): the fields of the chosen kind (Infisical or Vault) and, for Vault, of
// the chosen sign-in (token or AppRole); the hidden ones are not sent. Without JavaScript every field shows
// and the server takes those of the kind.
(() => {
  for (const form of document.querySelectorAll("[data-store-form]")) {
    const kind = form.querySelector("[data-store-kind]");
    const auth = form.querySelector("[data-vault-auth]");
    const show = () => {
      for (const part of form.querySelectorAll("[data-store-of]")) {
        if (kind) part.hidden = part.dataset.storeOf !== kind.value;
      }
      for (const part of form.querySelectorAll("[data-auth-of]")) {
        part.hidden = part.closest("[data-store-of]").hidden || (auth && part.dataset.authOf !== auth.value);
      }
      for (const control of form.querySelectorAll("[data-store-of] input, [data-store-of] select")) {
        control.disabled = Boolean(control.closest("[hidden]"));
      }
    };
    if (kind) kind.addEventListener("change", show);
    if (auth) auth.addEventListener("change", show);
    show();
  }
})();
