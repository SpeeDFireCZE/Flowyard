// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings → Tasks and backups (loaded with defer after app.js): while a task runs the page asks for its end, then puts in
// place what its card says of the last run and the list of the backups, and says so in a toast (the owner, 28. 12.: it went
// on saying Running until somebody loaded it again). What is typed into the forms and the place on the page stay. Nothing
// changes out of sight or under an open dialog (Restore): the page asks at once when it is seen again. Without JavaScript
// the card says to reload.
(() => {
  const EVERY = 2000; // ms between two questions; more while the server does not answer
  const AWAY = 10000;
  let timer = null;
  let asking = false;

  const seen = () => !document.hidden && !document.querySelector("dialog[open]");
  const card = (name, page = document) => page.querySelector(`[data-task="${name}"]`);
  const waited = () => [...document.querySelectorAll("[data-task-running]")].map((one) => one.closest("[data-task]").dataset.task);

  function later(wait) {
    window.clearTimeout(timer);
    if (!asking && seen() && waited().length) timer = window.setTimeout(look, wait);
  }

  async function look() {
    asking = true;
    const wait = await ask().catch(() => AWAY);
    asking = false;
    if (wait) later(wait);
  }

  // How long until the next question; nothing once nobody is signed in: the page stays, with what is typed in it.
  async function ask() {
    const said = await get("/settings/tasks/running");
    if (!said) return null;
    const { running } = JSON.parse(said);
    const ended = waited().filter((name) => !running.includes(name));
    const text = ended.length ? await get("/settings?section=tasks") : null;
    if (text && seen()) putInPlace(ended, new DOMParser().parseFromString(text, "text/html"));
    return EVERY;
  }

  async function get(address) {
    const answer = await fetch(address);
    if (answer.redirected || answer.status === 401 || answer.status === 403) return null;
    if (!answer.ok) throw new Error(String(answer.status));
    return answer.text();
  }

  function putInPlace(ended, page) {
    putBackups(page.querySelector("[data-backups]"));
    for (const name of ended) {
      const [now, fresh] = [card(name), card(name, page)];
      now.querySelector("[data-task-facts]").replaceWith(document.importNode(fresh.querySelector("[data-task-facts]"), true));
      now.querySelector("[data-task-run]").disabled = fresh.querySelector("[data-task-run]").disabled;
      window.flowyard?.showToast(fresh.querySelector("template[data-task-ended]"));
    }
  }

  // The focus stays at the same button of the same backup.
  function putBackups(fresh) {
    const list = document.querySelector("[data-backups]");
    const row = document.activeElement.closest("[data-backup]");
    const at = row ? [...row.querySelectorAll("a, button")].indexOf(document.activeElement) : -1;
    list.replaceChildren(...document.importNode(fresh, true).childNodes);
    const same = row && [...list.querySelectorAll("[data-backup]")].find((one) => one.dataset.backup === row.dataset.backup);
    same?.querySelectorAll("a, button")[at]?.focus({ preventScroll: true });
  }

  document.addEventListener("visibilitychange", () => later(0));
  document.addEventListener("close", () => later(0), true); // of a dialog: it does not bubble
  later(EVERY / 2);
})();
