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
  // list (names only) comes from /credentials/secrets for the vault, project and workflow chosen.
  for (const form of document.querySelectorAll("[data-credential-form]")) {
    const store = form.querySelector("[data-credential-store]");
    if (!store) continue;
    const status = form.querySelector("[data-secret-status]");
    const picks = [...form.querySelectorAll("[data-secret-pick]")];
    let asked = 0;
    const fill = (lists) => {
      for (const pick of picks) {
        const select = pick.querySelector("select");
        const wanted = select.dataset.current || select.value;
        const refs = (lists && lists[select.dataset.secretChoice]) || [];
        while (select.options.length > 1) select.remove(1);
        for (const ref of refs) select.add(new Option(ref, ref, false, ref === wanted));
        pick.hidden = !lists;  // inside a field of another kind it stays out of sight with that field
        select.disabled = !lists;
      }
    };
    const load = async () => {
      const project = (form.querySelector("[data-credential-project]") || {}).value || form.dataset.project;
      const whole = form.querySelector("[data-whole-project]");
      const workflow = whole && !whole.checked ? (form.querySelector("select[name=workflow]") || {}).value || "" : "";
      if (status) status.hidden = true;
      const mine = ++asked;  // Flowyard too: an older vault's answer arriving later is dropped (review of plan 25)
      if (!store.value || !project) return fill(null);
      try {
        const answer = await fetch(`/credentials/secrets?store=${encodeURIComponent(store.value)}` +
          `&project=${encodeURIComponent(project)}&workflow=${encodeURIComponent(workflow)}`,
          { credentials: "same-origin", headers: { Accept: "application/json" } });
        const lists = answer.ok ? await answer.json() : { error: answer.statusText };
        if (mine !== asked) return;
        if (lists.error) {
          fill(null);
          if (status) { status.textContent = lists.error; status.hidden = false; }
          return;
        }
        fill(lists);
      } catch (error) {
        if (mine === asked) fill(null);
      }
    };
    for (const control of form.querySelectorAll("[data-credential-store], [data-credential-project], " +
                                                "[data-whole-project], select[name=workflow], [data-credential-type]")) {
      control.addEventListener("change", load);
    }
    load();
  }
})();
