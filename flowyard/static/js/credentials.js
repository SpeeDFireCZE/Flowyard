// SPDX-License-Identifier: AGPL-3.0-or-later
// New credential (plan 21): the fields of the values of the chosen kind only, and only theirs sent (each kind
// has its own list of choices, review of plan 22); without JavaScript every field shows, each saying in its
// place whose it is.
(() => {
  for (const form of document.querySelectorAll("[data-credential-form]")) {
    const kind = form.querySelector("[data-credential-type]");
    if (!kind) continue;
    const show = () => {
      for (const field of form.querySelectorAll("[data-value-of]")) {
        field.hidden = !field.dataset.valueOf.split(" ").includes(kind.value);
        for (const control of field.querySelectorAll("input, select, textarea")) control.disabled = field.hidden;
      }
      for (const hint of form.querySelectorAll("[data-hint-of]")) {  // read with its field only while its kind is chosen
        const field = document.getElementById(hint.dataset.hintOf);
        const others = (field.getAttribute("aria-describedby") || "").split(" ").filter((id) => id && id !== hint.id);
        const said = hint.hidden ? others : [...others, hint.id];
        if (said.length) field.setAttribute("aria-describedby", said.join(" "));
        else field.removeAttribute("aria-describedby");
      }
    };
    kind.addEventListener("change", show);
    show();
  }
  // Where it is used (plan 24): the workflow's list only while For the whole project is not ticked, and on
  // New only the workflows of the chosen project (each option says whose it is).
  for (const form of document.querySelectorAll("form")) {
    const whole = form.querySelector("[data-whole-project]");
    const choice = form.querySelector("[data-workflow-choice]");
    if (!whole || !choice) continue;
    const project = form.querySelector("[data-credential-project]");
    const select = choice.querySelector("select");
    const show = () => {
      choice.hidden = whole.checked;
      select.disabled = whole.checked;
      if (!project) return;
      for (const option of select.options) {
        const other = option.dataset.project !== undefined && option.dataset.project !== project.value;
        option.hidden = other;
        option.disabled = other;
        if (other && option.selected) select.value = "";
      }
    };
    whole.addEventListener("change", show);
    if (project) project.addEventListener("change", show);
    show();
  }
  // Values kept in a vault (plan 24): a secret field may take a secret of the project or of its workflow; the
  // list (names only) comes from /credentials/secrets for the vault, project and workflow chosen, once the
  // form's dialog opens: a page that is only read asks no vault.
  for (const form of document.querySelectorAll("[data-credential-form]")) {
    const store = form.querySelector("[data-credential-store]");
    if (!store) continue;
    const status = form.querySelector("[data-secret-status]");
    const picks = [...form.querySelectorAll("[data-secret-pick]")];
    const say = (words) => { if (status) { status.textContent = words; status.hidden = !words; } };
    let asked = 0;
    const fill = (lists) => {
      for (const pick of picks) {
        const select = pick.querySelector("select");
        // the stored one the first time only: chosen anew, it went back to the old one without a word
        const wanted = select.options.length > 1 ? select.value : select.dataset.current || "";
        const refs = (lists && lists[select.dataset.secretChoice]) || [];
        if (lists) {
          while (select.options.length > 1) select.remove(1);
          for (const ref of refs) select.add(new Option(ref, ref, false, ref === wanted));
        }
        pick.hidden = !lists;
        select.disabled = !lists || Boolean(pick.closest("[data-value-of][hidden]"));  // another kind's is never sent
      }
    };
    const load = async () => {
      const project = (form.querySelector("[data-credential-project]") || {}).value || form.dataset.project;
      const whole = form.querySelector("[data-whole-project]");
      const workflow = whole && !whole.checked ? (form.querySelector("select[name=workflow]") || {}).value || "" : "";
      say("");
      const mine = ++asked;  // Flowyard too: an older vault's answer arriving later is dropped (review of plan 25)
      if (!store.value || !project) return fill(null);
      try {
        const answer = await fetch(`/credentials/secrets?store=${encodeURIComponent(store.value)}` +
          `&project=${encodeURIComponent(project)}&workflow=${encodeURIComponent(workflow)}`,
          { credentials: "same-origin", headers: { Accept: "application/json" } });
        const lists = answer.ok && !answer.redirected ? await answer.json() : { error: form.dataset.unread };
        if (mine !== asked) return;
        say(lists.error || lists.note || "");  // a note: not all of them
        fill(lists.error ? null : lists);
      } catch (error) {
        if (mine === asked) { say(form.dataset.unread); fill(null); }
      }
    };
    for (const control of form.querySelectorAll("[data-credential-store], [data-credential-project], " +
                                                "[data-whole-project], select[name=workflow], [data-credential-type]")) {
      control.addEventListener("change", load);
    }
    const dialog = form.closest("dialog");
    if (!dialog || dialog.open) load();
    else {
      new MutationObserver((_changes, watching) => {
        if (!dialog.open) return;
        watching.disconnect();
        load();
      }).observe(dialog, { attributeFilter: ["open"] });
    }
  }
})();
