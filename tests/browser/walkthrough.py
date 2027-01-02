# SPDX-License-Identifier: AGPL-3.0-or-later
"""Walk through Flowyard in headless Chromium: setup, sign-in and languages, then every page in
both themes at 1440 and 520 px, the phone menu, the toast, the place kept after a save and the
pages without JavaScript. Then the overview and the projects: an owner creates a team project
and two workflows, filters them (the search in place and without JavaScript, the project, the
tag), moves, duplicates and deletes through the rows' menus and dialogs, opens one, and the
overview, the projects, a project and a workflow are checked with each of their dialogs in both
themes at both widths.

Then users, groups, the members of a project and API keys: the owner adds people and a group,
gives the group the editor's role and a person the viewer's in the team project (Members), makes
a service key that reads only the workflows and a key of her own (each shown once: not after a
reload, nor through its address again, nor on the way back), uses both from a script (httpx, as
curl would) and finds the requests in the usage log, sets a person's password and deletes another
who alone owns a team project, which she takes over. Settings (Users, Groups, API), My account
and Members with their dialogs are checked in both themes at both widths, and without JavaScript
through the dialogs' addresses. The viewer signs in in a browser of their own and finds no
action to change anything; disabled, their session ends; enabled again without JavaScript.

After the first steps every page is checked in Czech (the longer language): the theme, no
horizontal overflow (nothing sticking out of the content or of an open dialog either), the fonts
loaded, a focus ring on every element Tab reaches, no CSP violation and no console error.
Screenshots are NN-<page>-<theme>-<width>.png, the theme being the one the page shows (the
sign-in page is always dark). Run through tests/browser/run_live.sh (it starts and stops the
server); WALK_ONLY=<a function's name>,... walks only those parts after the first sign-in."""
import html
import json
import os
import re
import shlex
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))  # flowyard, to write a found release (a_new_release)
from cdp import Browser  # noqa: E402
from tests.fakes.http import Handler  # noqa: E402

base, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
results = []
left_out = []  # parts not walked through on this machine, and why
INSIDE = "127.0.0.1\n" + os.environ.get("FLOWYARD_TEST_PG_HOST", "localhost")  # hosts the runs may reach here
EMAIL, PASSWORD = "owner@example.com", "owner-password-1"
WIDE, PHONE, HEIGHT = 1440, 520, 900
# On a phone: the menu button (a checkbox and its label) has opened the panel below the top row.
MENU_OPEN = "getComputedStyle(document.querySelector('.sidebar-body')).display !== 'none'"

# The theme, the overflow and the fonts of the page (after the fonts are loaded or failed).
PAGE_STATE = """(async function () {
  await document.fonts.ready;
  const ui = [...document.fonts].filter(f => f.family.replace(/"/g, '') === 'Outfit');
  return {theme: document.documentElement.dataset.theme, lang: document.documentElement.lang,
          overflow: document.documentElement.scrollWidth - innerWidth,
          failed: [...document.fonts].filter(f => f.status === 'error').map(f => f.family),
          ui: ui.length > 0 && ui.every(f => f.status === 'loaded')};
})()"""

# What sticks out sideways, of the open dialog (the page behind it is inert) or else of <main>:
# the box out of the window, an element out of the box, or text wider than its own box (unless
# the box clips it on purpose, as an ellipsis does). Screen-reader-only texts are left out.
STICKING_OUT = """(function () {
  const box = document.querySelector('dialog[open]') || document.querySelector('main');
  if (!box) return [];
  const name = e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')
    + (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\\s+/).join('.') : '');
  const r = box.getBoundingClientRect(), out = [];
  if (r.left < -0.5 || r.right > innerWidth + 0.5) out.push(name(box) + ' outside the window');
  // Inside a box with a scrollbar of its own (the log), or the editor's canvas, which pans and clips
  // its steps, wide content is meant: the box itself is checked.
  const scrolled = e => {
    for (let p = e.parentElement; p && p !== box; p = p.parentElement)
      if (['auto', 'scroll'].includes(getComputedStyle(p).overflowX) || p.classList.contains('vue-flow')) return true;
    return false;
  };
  // The canvas library's texts for screen readers, hidden like .sr-only.
  const unseen = e => e.closest('.sr-only') || e.matches('[id^="vue-flow__aria"], [id^="vue-flow__node-desc"], [id^="vue-flow__edge-desc"]');
  for (const e of box.querySelectorAll('*')) {
    const b = e.getBoundingClientRect();
    if (unseen(e) || b.width === 0 || b.height === 0 || scrolled(e)) continue;
    if (b.left < r.left - 0.5 || b.right > r.right + 0.5) {
      out.push(name(e) + ' outside ' + name(box));
      continue;
    }
    const s = getComputedStyle(e), own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (own && s.display !== 'inline' && s.overflowX === 'visible' && e.scrollWidth > e.clientWidth + 1)
      out.push(name(e) + ' text wider than its box');
  }
  return out.slice(0, 6);
})()"""

# The element Tab reached and whether it shows a ring: a radio button's ring is drawn round its
# card, the phone menu checkbox's round its label (app.css).
FOCUS_RING = """(function (walk) {
  const e = document.activeElement;
  if (!e || e === document.body || e === document.documentElement) return {end: true};
  if (e.__walk === walk) return {end: true};
  e.__walk = walk;
  let shown = e;
  if (e.matches('.radio-card input')) shown = e.closest('.radio-card');
  else if (e.matches('.nav-toggle')) shown = e.nextElementSibling;
  const s = getComputedStyle(shown), r = shown.getBoundingClientRect();
  const name = e.tagName.toLowerCase() + (e.className ? '.' + String(e.className).split(' ')[0] : '')
    + (e.name ? '[' + e.name + (e.type === 'password' ? '' : '=' + e.value) + ']' : '') + ' "' + (e.textContent || '').trim().slice(0, 30) + '"';
  return {end: false, name: name,
          ring: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2 && r.width > 0 && r.height > 0};
})"""

# Where the toast is and whether it is seen: in the window, opaque, and the topmost thing at its
# own centre (nothing covers it); whether it floats, stands clear above the heading, and what its
# live region (the element after it) says to a screen reader.
TOAST_STATE = """(function () {
  const t = document.querySelector('[data-toast]');
  if (!t) return null;
  const r = t.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  const h = document.querySelector('main h1'), region = t.nextElementSibling;
  return {text: t.textContent.trim(), floating: getComputedStyle(t).position === 'fixed',
          close: !t.querySelector('[data-toast-close]').hidden,
          announced: region && region.hasAttribute('data-toast-announce') ? region.textContent : null,
          above_heading: !!h && r.bottom <= h.getBoundingClientRect().top,
          seen: r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight
                && getComputedStyle(t).opacity === '1' && !!hit && t.contains(hit)};
})()"""
# The toast is there and app.js has filled its live region.
TOAST_ANNOUNCED = ("document.querySelector('[data-toast]') "
                   "&& document.querySelector('[data-toast-announce]').textContent !== ''")
THEME_SWITCH = ".sidebar-foot form[action='/account/theme'] button"
# The toast has come in (app.js: a short animation from transparent).
TOAST_STILL = "document.querySelector('[data-toast]').getAnimations().length === 0"


def check(condition, label, detail=""):
    results.append((f"{len(results) + 1} {label}", bool(condition), "" if condition else detail))


def fill(b, selector, value):
    b.js(f"document.querySelector({json.dumps(selector)}).value = {json.dumps(value)}")


def text(b):
    return b.js("document.body.innerText")


def steady(b, expression):
    """What an expression gives once it has given the same for half a second. The canvas draws in several goes: a look in the
    middle of them sees some of the connections, and one before them those there were."""
    ends, since, last = time.monotonic() + 10, time.monotonic(), b.js(expression)
    while time.monotonic() - since < 0.5 and time.monotonic() < ends:
        time.sleep(0.05)
        if (now := b.js(expression)) != last:
            since, last = time.monotonic(), now
    return last


def press(b, selector):
    """Click an element after scrolling it into the window (the mouse only reaches what is seen), as a person does: by the
    wheel, which ends the page's own way back to where it was before a save."""
    if not b.js(f"!!document.querySelector({json.dumps(selector)})"):
        raise RuntimeError(f"nothing to press: {selector}")
    b.js(f"window.dispatchEvent(new Event('wheel')); document.querySelector({json.dumps(selector)}).scrollIntoView({{block: 'center'}})")
    b.click(selector)


def save_to(b, target, title=None):
    """Save from the editor's one Save button: it drops down to UAT and production (plan 17, Task 1); a save asks for
    the version's name and notes (the owner, 7. 12.), here as offered unless `title`."""
    press(b, "[data-save-menu]")
    loaded(b, f"!!document.querySelector('[data-save={target}]')")
    press(b, f"[data-save={target}]")
    loaded(b, "!!document.querySelector('[data-save-dialog][open]')")
    if title is not None:
        b.js(f"(() => {{ const e = document.querySelector('[data-save-title]'); e.value = {json.dumps(title)};"
             " e.dispatchEvent(new Event('input')); })()")
    press(b, "[data-save-confirm]")


def press_slowly(b, selector):
    """A press that lasts as long as a person's: a button that moves away meanwhile gets no click."""
    x, y = b.centre(selector)
    b.mouse("mouseMoved", x, y)
    b.mouse("mousePressed", x, y, buttons=1)
    time.sleep(0.15)
    b.mouse("mouseReleased", x, y, buttons=0)


def look_away(b):
    """Another tab of the browser looked at, and back; whether the page was hidden meanwhile."""
    mine = b.command("Target.getTargetInfo")["targetInfo"]["targetId"]
    other = b.command("Target.createTarget", url="about:blank")["targetId"]
    hidden = until(b, "document.visibilityState === 'hidden'")
    b.command("Target.activateTarget", targetId=mine)
    b.command("Target.closeTarget", targetId=other)
    return hidden and until(b, "document.visibilityState === 'visible'")


def open_step(b, selector):
    """Open a step's window in the editor: a click shows the bar over the step, Edit opens it (plan 19). A click
    while the canvas still moves into view (a busy machine) can miss: then it clicks again, three times at most."""
    for _attempt in range(3):
        b.click(selector)
        if until(b, "!!document.querySelector('[data-step-edit]')", timeout=3):
            break
    loaded(b, "!!document.querySelector('[data-step-edit]')")
    press(b, "[data-step-edit]")


def store_step(b, step_type):
    """The selector of the store's step `step_type`, its section opened first when folded (plan 69: the store opens
    folded)."""
    selector = f".store [data-step-type='{step_type}']"
    loaded(b, f"!!document.querySelector({json.dumps(selector)})")
    if not b.js(f"!!document.querySelector({json.dumps(selector)}).offsetParent"):
        b.js(f"document.querySelector({json.dumps(selector)}).closest('[data-store-section]')"
             ".querySelector('[data-store-toggle]').click()")
        loaded(b, f"!!document.querySelector({json.dumps(selector)}).offsetParent")
    return selector


def loaded(b, condition="true"):
    b.wait_for(f"document.readyState === 'complete' && ({condition})")


GONE_RUNS = []  # the ids of those the walk deletes while a page follows them


def expected(entry):
    """A wrong password answers 401, the refused forms of My account and a service key without an
    area 422; Chromium logs them as network errors."""
    return ("401" in entry and entry.endswith("/login")) or \
        ("422" in entry and entry.endswith(("/account/password", "/account/language", "/settings/api/keys"))) or \
        (("409" in entry or "422" in entry) and entry.endswith("/save")) or \
        ("422" in entry and entry.endswith("/api/v1/credentials")) or \
        ("422" in entry and entry.endswith("/runs") and "/api/v1/workflows/" in entry) or \
        ("410" in entry and "/password/set?token=" in entry) or \
        (("422" in entry or "401" in entry) and "/form/" in entry) or \
        ("422" in entry and entry.endswith("/settings/database/test")) or \
        ("422" in entry and entry.endswith("/api/v1/schedule/next-runs")) or \
        ("422" in entry and "/api/v1/lookups?" in entry) or \
        (("409" in entry or "401" in entry) and entry.endswith(("/draft", "/check"))) or \
        ("404" in entry and entry.endswith("/favicon.ico") and base not in entry) or \
        ("404" in entry and entry.endswith(tuple(f"/api/v1/runs/{run}" for run in GONE_RUNS)))
    # 404 of a run: one that was deleted while the page followed it (plan 97)
    # 422 of /api/v1/lookups: a service's refusal said under its field (plan 67)
    # 409 and 401 of a draft: another window's work, a session that is over, both said (the_editor_loses_nothing)
    # favicon.ico: of the walk-through's own provider
    # 422 of /form/…: a refused send shown with its problems; 401 of /form/…: a form's sign-in (plan 29)
    # 422 of /settings/database/test: a target refused in words (plan 48)
    # 422 of /api/v1/schedule/next-runs: a cron that does not read, said under it (plan 63)
    # 410 of /password/set: a link that no longer works, said on its page (3. 12.)
    # 422 of /api/v1/workflows/…/runs: Run refused on the workflow's page, said in its window (plan 28b)
    # /save: 409 that met a newer version (E6), 422 with credentials the saver may not use (plan 87)
    # 422 of /api/v1/credentials: a name left empty in the editor's window of a new credential (plan 25)


class Errors:
    """CSP violations, JS exceptions and console errors since the last look, for each browser (the
    owner's and the viewer's). A violation is also a console error ([security]), so it is seen
    without scripts too, when the CSP watcher cannot run."""

    def __init__(self):
        self.seen = {}  # id of the browser: (console errors, exceptions) looked at already
        self.all = []

    def fresh(self, b):
        console, exceptions = self.seen.get(id(b), (0, 0))
        found = [f"CSP {v}" for v in b.csp_violations()]  # this document's, while scripts run
        found += [e for e in b.console_errors[console:] if not expected(e)]
        found += [f"exception {e}" for e in b.exceptions[exceptions:]]
        self.seen[id(b)] = (len(b.console_errors), len(b.exceptions))
        self.all += found
        return found


errors = Errors()
shots = iter(range(7, 1000))  # 01-06 are the first walk-through's
walks = iter(range(1, 10000))


def shoot(b, name):
    """The whole page: the window is made as tall as the page for the shot, so the side panel
    (100vh, sticky) reaches the bottom as it does while scrolling."""
    width, height = b.js("innerWidth"), b.js("document.documentElement.scrollHeight")
    if height > HEIGHT:
        b.viewport(width, height)
    b.screenshot(str(out / f"{next(shots):02d}-{name}.png"))
    if height > HEIGHT:
        b.viewport(width, HEIGHT)


def focus_gaps(b, presses=40):
    """Tab through the page from where the focus is: the elements without a visible ring."""
    walk, gaps = next(walks), []
    for _ in range(presses):
        b.tab()
        state = b.js(f"({FOCUS_RING})({walk})")
        if state["end"]:
            break
        if not state["ring"]:
            gaps.append(state["name"])
    return gaps


def look(b, label, name, theme, width):
    """Check the page in the window and take its screenshot NN-<name>-<theme>-<width>.png."""
    state = b.js(PAGE_STATE)
    shoot(b, f"{name}-{theme}-{width}")
    problems = [] if state["theme"] == theme else [f"theme {state['theme']}"]
    problems += [] if state["lang"] == "cs" else [f"language {state['lang']}"]
    problems += [f"{state['overflow']} px wider than the window"] if state["overflow"] > 0 else []
    problems += [f"sticks out: {what}" for what in b.js(STICKING_OUT)]
    problems += [f"font failed: {f}" for f in state["failed"]] + ([] if state["ui"] else ["Outfit not loaded"])
    problems += [f"no focus ring: {g}" for g in focus_gaps(b)]
    problems += errors.fresh(b)
    check(not problems, f"{label} ({theme}, {width} px)", "; ".join(problems))


def sign_in(b, email=EMAIL, password=PASSWORD, page="location.pathname === '/'"):
    """One step, or two while a provider of single sign-on is on (the name first; plan 15)."""
    fill(b, "input[name=email]", email)
    if not b.js("!!document.querySelector('input[name=password]')"):
        press(b, "form[action='/login'] button")
        loaded(b, "!!document.querySelector('input[name=password]')")
    fill(b, "input[name=password]", password)
    press(b, "form[action='/login'] button")
    loaded(b, page)


def open_menu(b):
    if not b.js(MENU_OPEN):
        press(b, ".menu-button")
    b.wait_for(MENU_OPEN)


def sign_out(b, width):
    if width == PHONE:
        open_menu(b)
    press(b, "form[action='/logout'] button")
    loaded(b, "location.pathname === '/login'")


def choose_the_database(b):
    """Plan 27: with no database chosen (run_live.sh without a database URL) every address asks for it; a PostgreSQL
    on a port nobody listens on is refused with what to do (the password never written back), SQLite is saved, and
    the setup of the first account follows. With FLOWYARD_DATABASE_URL set nothing is asked."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/workflows/1")
    loaded(b)
    if not b.js("!!document.querySelector('[data-choice-save]')"):
        check(bool(os.environ.get("FLOWYARD_DATABASE_URL")),
              "a database set by FLOWYARD_DATABASE_URL is never asked for (plan 27)", text(b)[:200])
        return
    waiting = b.js("(async () => (await (await fetch('/healthz')).json()).status)()")
    kinds = "[!!document.querySelector('.choose-database-postgres').offsetParent," \
            " !!document.querySelector('.choose-database-sqlite').offsetParent]"
    shown = [b.js(kinds)]  # PostgreSQL's hidden with SQLite (3. 12.), SQLite's file hidden with PostgreSQL (plan 75)
    press(b, "[data-choice-kind=postgresql]")
    shown.append(b.js(kinds))
    check(shown == [[False, True], [True, False]], "PostgreSQL's fields show only once PostgreSQL is chosen, SQLite's "
                                                   "file only with SQLite (the owner, 3. 12.; plan 75)",
          json.dumps(shown))
    fill(b, "#choice-host", "127.0.0.1")
    fill(b, "#choice-port", "1")
    fill(b, "#choice-database", "flowyard")
    fill(b, "#choice-user", "flowyard")
    fill(b, "#choice-password", "typed-pw-1")
    press(b, "[data-choice-test]")
    loaded(b, "!!document.querySelector('[data-choice-problem]')")
    refused = b.js("""[document.querySelector('[data-choice-problem]').textContent.trim().length > 0,
      document.querySelector('#choice-password').value, document.querySelector('#choice-host').value,
      document.querySelector('[data-choice-kind=postgresql]').checked,
      !document.documentElement.outerHTML.includes('typed-pw-1')]""")
    _both_themes_and_a_phone(b, "choose-the-database")
    b.phone(390, 844)
    phone = b.js("""(() => { const save = document.querySelector('[data-choice-save]').getBoundingClientRect();
      return [document.documentElement.scrollWidth <= innerWidth, save.right <= innerWidth]; })()""")
    b.desktop(WIDE, HEIGHT)
    check(waiting == "choose_database" and refused == [True, "", "127.0.0.1", True, True] and phone == [True, True],
          "every address asks for the database first; a PostgreSQL that does not answer is refused with what to do, "
          "the password never written back, the page whole on a phone (plan 27)", json.dumps([waiting, refused, phone]))
    press(b, "[data-choice-kind=sqlite]")
    press(b, "[data-choice-save]")
    loaded(b, "!!document.querySelector('[data-choice-starting]') || location.pathname === '/setup'")
    started = until(b, "location.pathname === '/setup' && !!document.querySelector(\"form[action='/setup']\")", timeout=40)
    check(started, "Save chooses SQLite, Flowyard starts and opens the setup of the first account (plan 27)",
          b.js("location.pathname"))


def foundation(b):
    """Setup, sign-in and the languages (the first walk-through), in a browser that asks for Czech:
    English is the default until somebody chooses Czech, whatever the browser asks for."""
    b.command("Network.setExtraHTTPHeaders", headers={"Accept-Language": "cs-CZ,cs;q=0.9"})
    b.goto(base + "/")
    b.wait_for("location.pathname === '/setup'")
    check(b.js("document.querySelector('h1').textContent") == "Create the first account"
          and b.js("document.querySelector('select[name=language]').value") == "en",
          "setup page in English with English preselected, though the browser asks for Czech")
    b.screenshot(str(out / "01-setup.png"))
    fill(b, "input[name=name]", "Olivia Owner")
    fill(b, "input[name=email]", "Owner@Example.com")
    fill(b, "input[name=password]", PASSWORD)
    b.click("form[action='/setup'] button")
    loaded(b, "location.pathname === '/'")
    check(b.js("document.querySelector('h1').textContent.trim()") == "Overview"
          and "There is no workflow yet." in text(b), "signed in right after setup, on the empty overview")
    b.screenshot(str(out / "02-overview-en.png"))

    b.goto(base + "/account")
    press(b, "input[name=language][value=cs]")
    press(b, "form[action='/account/language'] button")
    loaded(b, "document.querySelector('[data-toast]') && document.documentElement.lang === 'cs'")
    check(b.js("document.documentElement.lang") == "cs" and "Můj účet" in text(b), "own language Czech")
    b.screenshot(str(out / "03-account-cs.png"))
    press(b, "input[name=language][value='']")
    b.js("window.walkedBefore = true")
    press(b, "form[action='/account/language'] button")
    loaded(b, "!window.walkedBefore && document.querySelector('[data-toast]')")
    check(b.js("document.documentElement.lang") == "en" and "Same as the instance (English)" in text(b),
          "back to the instance default (English), though the browser asks for Czech", b.js("document.documentElement.lang"))

    b.goto(base + "/settings")
    press(b, "input[name=default_language][value=cs]")
    press(b, "form[action='/settings/interface'] button")
    loaded(b, "document.querySelector('[data-toast]')")
    check(b.js("document.documentElement.lang") == "cs" and "Výchozí jazyk" in text(b), "instance default Czech")
    b.screenshot(str(out / "04-settings-cs.png"))

    b.click("form[action='/logout'] button")
    loaded(b, "location.pathname === '/login'")
    check(b.js("document.querySelector('h1').textContent") == "Přihlásit se", "sign-in page in Czech")
    fill(b, "input[name=email]", EMAIL)
    fill(b, "input[name=password]", "wrong-password")
    b.click("form[action='/login'] button")
    loaded(b, "document.querySelector('.problems')")
    check("Nesprávný e-mail nebo heslo." in text(b), "wrong password message in Czech")
    b.screenshot(str(out / "05-login-error-cs.png"))
    sign_in(b)
    check(b.js("document.querySelector('h1').textContent.trim()") == "Přehled"
          and "Zatím tu není žádné workflow." in text(b), "signed in again, the overview in Czech")
    b.screenshot(str(out / "06-overview-cs.png"))
    errors.fresh(b)  # the first walk-through has its own checks at the end


def every_page(b, theme, width):
    """The overview, My account, Settings, on a phone the open menu, then sign-in after signing out."""
    b.viewport(width, HEIGHT)
    for path, name, label in (("/", "overview", "the overview"), ("/account", "account", "My account"),
                              ("/settings", "settings", "Settings")):
        b.goto(base + path)
        look(b, label, name, theme, width)
        if name == "settings" and width == PHONE:
            go = b.js("(function () { const e = document.querySelector('.tabs-select button[type=submit]');"
                      " const r = e && e.getBoundingClientRect(); return !!r && r.width > 0 && r.height > 0; })()")
            check(go, f"the section select has its Go button with JavaScript too ({theme}, {width} px)")
    if width == PHONE:
        b.goto(base + "/")
        open_menu(b)
        foot = b.js("[...document.querySelectorAll('.sidebar-foot button, .account-button')]"
                    ".every(e => { const r = e.getBoundingClientRect(); return r.height > 0 && r.bottom <= innerHeight; })")
        check(foot, f"the menu button opens the menu with its foot ({theme}, {width} px)")
        look(b, "the open menu", "menu", theme, width)
    sign_out(b, width)
    look(b, f"sign-in page after signing out of the {theme} theme", "login", "dark", width)  # always dark
    sign_in(b)


def switch_to_light(b):
    """The switch at the foot of the side panel changes the theme and comes back to the page."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    label = b.js(f"document.querySelector({json.dumps(THEME_SWITCH)}).textContent.trim()")
    press(b, THEME_SWITCH)
    loaded(b, "document.documentElement.dataset.theme === 'light'")
    check(b.js("location.pathname") == "/" and label == "Přepnout na světlý vzhled",
          "the panel's switch turns the theme light on the same page", label)
    errors.fresh(b)


def switch_after_a_refused_form(b):
    """A refused form (a wrong current password) draws My account at the form's POST address; the
    panel's switch there comes back to My account, not to an error page. Then light again."""
    b.goto(base + "/account")
    fill(b, "input[name=current_password]", "not-the-password")
    fill(b, "input[name=new_password]", "brand-new-password-1")
    press(b, "form[action='/account/password'] button")
    loaded(b, "location.pathname === '/account/password' && document.querySelector('.problems')")
    press(b, THEME_SWITCH)
    loaded(b, "document.documentElement.dataset.theme === 'dark'")
    heading = b.js("document.querySelector('h1').textContent.trim()")
    check(b.js("location.pathname") == "/account" and heading == "Můj účet",
          "after a refused form the panel's switch comes back to My account", heading)
    press(b, THEME_SWITCH)
    loaded(b, "document.documentElement.dataset.theme === 'light'")
    errors.fresh(b)


def focus_of(b, element_id):
    """Whether the focus comes to the element `element_id` within 3 s."""
    try:
        b.wait_for(f"document.activeElement && document.activeElement.id === {json.dumps(element_id)}", timeout=3)
        return True
    except TimeoutError:
        return False


def links_move_the_focus(b):
    """The skip link hands the focus to the content, and the summary's link of a refused choice of
    cards (a language Flowyard does not have, as a tampered form sends it) to the group of cards."""
    b.goto(base + "/account")
    b.js("document.querySelector('.skip-link').click()")
    check(focus_of(b, "content"), "the skip link hands the focus to the content",
          b.js("document.activeElement.id || document.activeElement.tagName"))
    b.js("document.querySelector('input[name=language][value=cs]').value = 'xx'")
    press(b, "input[name=language][value=xx]")
    press(b, "form[action='/account/language'] button")
    loaded(b, "location.pathname === '/account/language' && document.querySelector('.problems a')")
    press(b, ".problems a[href='#field-language']")
    check(focus_of(b, "field-language"), "the summary's link moves the focus to the group of cards",
          b.js("document.activeElement.id || document.activeElement.tagName"))
    errors.fresh(b)


def the_toast_leaves_the_focus_free(b):
    """WCAG 2.4.11 (left from the look review): a success toast goes when the focus lands on a
    control under it, instead of covering it for up to 6 s."""
    b.viewport(WIDE, 420)  # short, so a control of the page can be scrolled under the toast
    try:
        b.goto(base + "/account")
        press(b, "form[action='/account/language'] button")
        loaded(b, TOAST_ANNOUNCED)
        b.wait_for(TOAST_STILL)
        # A control below the toast that it would cover once scrolled up (also across: the toast
        # is centred over the content), measured again after the scroll.
        under = b.js("""(() => {
          const box = () => document.querySelector('[data-toast]').getBoundingClientRect();
          const toast = box();
          const control = [...document.querySelectorAll('main input, main select, main button')]
            .find(e => { const r = e.getBoundingClientRect();
                         return e.offsetParent && r.top > toast.bottom && r.left < toast.right && r.right > toast.left; });
          window.scrollBy(0, control.getBoundingClientRect().top - toast.top - 4);
          const place = control.getBoundingClientRect(), now = box();
          control.focus({preventScroll: true});
          return place.top < now.bottom && place.bottom > now.top && place.left < now.right && place.right > now.left;
        })()""")
        gone = until(b, "!document.querySelector('[data-toast]') || "
                        "document.querySelector('[data-toast]').classList.contains('is-leaving')", timeout=2)
    finally:
        b.viewport(WIDE, HEIGHT)
    check(under and gone, "a success toast goes when the focus lands on a control under it (WCAG 2.4.11)",
          json.dumps([under, gone]))
    errors.fresh(b)


def toast_with_js(b, theme):
    """After saving the language the toast floats under the top row, nothing covers it, and its
    live region says it. The address forgets ?saved=, so a reload shows no toast; the cross
    closes it and hands the focus to the content."""
    b.goto(base + "/account")
    press(b, "form[action='/account/language'] button")
    loaded(b, TOAST_ANNOUNCED)
    b.wait_for(TOAST_STILL)
    toast = b.js(TOAST_STATE)
    shoot(b, f"toast-{theme}-{PHONE}")
    check(toast and toast["seen"] and toast["floating"] and toast["close"] and toast["text"] == "Jazyk uložen."
          and toast["announced"] == "Jazyk uložen.",
          f"the toast after saving the language is seen and announced ({theme}, {PHONE} px)", json.dumps(toast))
    check(b.js("location.pathname + location.search") == "/account", "the address forgets ?saved= after the toast",
          b.js("location.href"))
    press(b, "[data-toast-close]")
    b.wait_for("!document.querySelector('[data-toast]') && !document.querySelector('[data-toast-announce]')")
    check(b.js("document.activeElement.id") == "content", "closing the toast hands the focus to the content",
          b.js("document.activeElement.tagName"))
    b.js("window.walkedBefore = true")
    b.command("Page.reload")
    loaded(b, "!window.walkedBefore")
    check(b.js(TOAST_STATE) is None, "a reload does not show the toast again")
    errors.fresh(b)


# The position of the first frame a page draws (a frame runs its requestAnimationFrame callbacks
# before it is painted): when it is already the kept one, the page did not jump.
FIRST_FRAME = "requestAnimationFrame(function () { window.__firstFrameY = scrollY; });"
# The theme card's save on My account (the panel's quick switch is a form to the same address).
THEME_CARD_SAVE = "main form[action='/account/theme'] button"
PASSWORD_CARD_SAVE = "main form[action='/account/password'] button"


def scrolled_to(b, selector):
    """Scroll so the element is in the middle of the window; the position reached."""
    b.js(f"document.querySelector({json.dumps(selector)}).scrollIntoView({{block: 'center'}})")
    return b.js("scrollY")


def keeps_the_place_after_saving(b, theme):
    """Saving the theme card lower down My account answers with the page where it was, already in
    its first frame, and the toast floats at the top of the window. A link (the account button,
    then the menu's Settings) starts its page at the top, also My account within the time the kept
    place holds."""
    b.viewport(PHONE, HEIGHT)
    probe = b.command("Page.addScriptToEvaluateOnNewDocument", source=FIRST_FRAME)["identifier"]
    b.goto(base + "/account")
    before = scrolled_to(b, THEME_CARD_SAVE)
    press(b, THEME_CARD_SAVE)
    loaded(b, TOAST_ANNOUNCED)
    b.wait_for(TOAST_STILL)
    after, first = b.js("scrollY"), b.js("window.__firstFrameY")
    toast = b.js(TOAST_STATE)
    check(before > 300 and abs(after - before) <= 2 and first is not None and abs(first - before) <= 2,
          f"saving the theme card keeps the place on My account, without a jump ({theme}, {PHONE} px)",
          f"before {before}, after {after}, first frame {first}")
    check(toast and toast["seen"] and toast["floating"] and toast["text"] == "Vzhled uložen.",
          f"the toast is seen at the top of the window after saving lower down ({theme}, {PHONE} px)",
          json.dumps(toast))
    down = scrolled_to(b, PASSWORD_CARD_SAVE)
    b.js("window.walkedBefore = true; document.querySelector('.account-button').click()")
    loaded(b, "!window.walkedBefore && location.pathname === '/account'")
    check(down > 300 and b.js("scrollY") == 0, "a link to My account starts at the top, a moment after a save there",
          f"from {down} to {b.js('scrollY')}")
    down = scrolled_to(b, PASSWORD_CARD_SAVE)
    b.js("document.querySelector(\"a.side-link[href='/settings']\").click()")
    loaded(b, "location.pathname === '/settings'")
    check(down > 300 and b.js("scrollY") == 0, "a link to another page starts at the top",
          f"from {down} to {b.js('scrollY')}")
    b.command("Page.removeScriptToEvaluateOnNewDocument", identifier=probe)
    errors.fresh(b)


def moved_after_saving(b, path, form):
    """How far, in px, a form's Save moved in the window over saving it: the page came back where it was, for the reader."""
    save = f"form[action='{form}'] .form-actions button[type=submit]"
    top = f"document.querySelector({json.dumps(save)}).getBoundingClientRect().top"
    b.goto(base + path)
    loaded(b, f"!!document.querySelector({json.dumps(save)})")
    time.sleep(0.6)  # what a script folds away or draws, before it is measured
    scrolled_to(b, save)
    before = b.js(f"window.walkedBefore = true; {top}")
    b.js(f"document.querySelector({json.dumps(save)}).click()")
    loaded(b, "!window.walkedBefore && !!document.querySelector('[data-toast]')")
    time.sleep(0.6)
    return round(b.js(top) - before)


def without_javascript(b):
    """On a phone without JavaScript: the menu opens, the panel's switch changes the theme back to
    dark, the toast stands in the page, and the section select has its Go button."""
    b.viewport(PHONE, HEIGHT)
    b.scripts(False)
    b.goto(base + "/account")
    open_menu(b)
    look(b, "no JS: the menu button opens the menu", "menu-nojs", "light", PHONE)
    press(b, THEME_SWITCH)
    loaded(b, "document.documentElement.dataset.theme === 'dark'")
    check(b.js("location.pathname") == "/account", "no JS: the panel's switch turns the theme dark on the same page")
    press(b, "form[action='/account/language'] button")
    loaded(b, "location.search.includes('saved=language')")
    b.wait_for(TOAST_STILL)
    toast = b.js(TOAST_STATE)
    check(toast and toast["seen"] and not toast["floating"] and not toast["close"] and toast["text"] == "Jazyk uložen."
          and toast["above_heading"],
          "no JS: the toast after saving the language stands in the page above the heading", json.dumps(toast))
    fades = b.js("getComputedStyle(document.querySelector('[data-toast]')).animationName")
    check(fades == "none", "no JS: the toast does not fade (noscript.css over app.css's fade for a page without app.js)",
          fades)
    look(b, "no JS: My account with the toast", "toast-nojs", "dark", PHONE)
    b.goto(base + "/settings")
    press(b, ".tabs-select button[type=submit]")
    loaded(b, "location.search === '?section=interface'")
    check("Výchozí jazyk" in text(b), "no JS: the section select's Go button opens the section")
    look(b, "no JS: Settings", "settings-nojs", "dark", PHONE)
    b.scripts(True)


# --- the overview, the projects and the dialogs ------------------------------------------------

TEAM, TEAM_TEXT = "Fakturace", "Faktury a účtenky celé firmy."
TEAM_COLOR = "#2e8b57"  # picked in the dialog instead of the colour it offers
# The colour field of the dialog New project: the picker's value and the preview beside it (the
# tile's class and colours, which /project-colors.css?c= brought, and the code it shows).
COLOR_PREVIEW = """(function () {
  const picker = document.getElementById('field-project_color'), preview = document.querySelector('[data-color-preview]');
  const tile = preview.querySelector('.tile'), style = getComputedStyle(tile);
  return {value: picker.value, hidden: preview.hidden, tile: tile.className, code: preview.querySelector('.color-code').textContent,
          fg: style.getPropertyValue('--pc-fg').trim(), bg: style.backgroundColor};
})()"""
RECEIPTS, REPORT = "Účtenky z e-mailu do účetnictví", "Report do chatu"
COPY = REPORT + " (kopie)"
# The workflows of the list as shown: name, project (only the overview has it) and tags.
ROWS = ("[...document.querySelectorAll('.workflow-row')].map(r => ({name: r.querySelector('.workflow-name')"
        ".textContent.trim(), project: (r.querySelector('.project-chip') || {textContent: ''}).textContent.trim(),"
        " tags: [...r.querySelectorAll('.tag')].map(t => t.textContent.trim())}))")
# The side panel's projects: name and number of workflows.
PANEL = ("[...document.querySelectorAll('.project-link')].map(a => [a.querySelector('.side-text').textContent,"
         " a.querySelector('.side-count').textContent])")
LIST_SETTLED = "!document.querySelector('[data-list]').classList.contains('is-loading')"


def names(b):
    return [row["name"] for row in b.js(ROWS)]


def by_name(b):
    return {row["name"]: row for row in b.js(ROWS)}


def toast_text(b):
    return b.js("(function () { const t = document.querySelector('[data-toast] .toast-text');"
                " return t ? t.textContent.trim() : null; })()")


def submitted(b, selector, condition="true"):
    """Press the submit button `selector` and wait for the page that answers (and `condition`)."""
    b.js("window.walkedBefore = true")
    press(b, selector)
    loaded(b, f"!window.walkedBefore && ({condition})")


def modal(b, dialog_id):
    """Wait until the dialog `dialog_id` is open as a modal (showModal) and has come in."""
    dialog = f"document.getElementById({json.dumps(dialog_id)})"
    b.wait_for(f"{dialog}.matches(':modal') && {dialog}.getAnimations().length === 0")


def came_back_open(b, dialog_id):
    """Whether the page came back with the dialog `dialog_id` open as a modal (the check after it
    says so when it did not)."""
    dialog = f"document.getElementById({json.dumps(dialog_id)})"
    return until(b, f"{dialog}.matches(':modal') && {dialog}.getAnimations().length === 0")


def click_outside(b):
    """A click on the backdrop in the window's top left corner, outside the dialog."""
    b.mouse("mouseMoved", 6, 6)
    b.mouse("mousePressed", 6, 6, buttons=1)
    b.mouse("mouseReleased", 6, 6, buttons=0)
    b.js("new Promise(r => setTimeout(r, 150))")  # a dialog that closes has its close event by then


def until(b, condition, timeout=5):
    """Whether `condition` comes true within `timeout` s; the check after it says what went wrong."""
    try:
        b.wait_for(condition, timeout=timeout)
        return True
    except TimeoutError:
        return False


def happens(what, timeout=15):
    """Whether `what()` comes true within `timeout` s: for what no page shows."""
    ends = time.monotonic() + timeout
    while not what() and time.monotonic() < ends:
        time.sleep(0.2)
    return what()


def escape(b, dialog_id):
    """Press Escape; whether the dialog `dialog_id` closes."""
    b.key("Escape", "Escape", 27)
    return until(b, f"!document.getElementById({json.dumps(dialog_id)}).open")


def in_row(b, name, selector):
    """A selector for the element `selector` in the row of the workflow `name` (marked for the walk)."""
    found = b.js(f"""(function () {{
      document.querySelectorAll('[data-walk]').forEach(e => e.removeAttribute('data-walk'));
      const row = [...document.querySelectorAll('.workflow-row')]
        .find(r => r.querySelector('.workflow-name').textContent.trim() === {json.dumps(name)});
      const e = row && row.querySelector({json.dumps(selector)});
      if (e) e.setAttribute('data-walk', '');
      return !!e;
    }})()""")
    if not found:
        raise LookupError(f"no {selector} in the row of {name}")
    return "[data-walk]"


def row_menu(b, name, item, shot=None):
    """Open the menu ⋯ of the row of `name` (and shoot it as `shot`), then press its item `item`
    (a selector)."""
    press(b, in_row(b, name, "[data-menu-button]"))
    b.wait_for("document.querySelector(\"[data-menu-button][aria-expanded='true']\")")
    if shot:
        shoot(b, shot)
    press(b, in_row(b, name, item))


def choose(b, select_id, value):
    """Choose `value` in the select `select_id` (the select says it changed, as when one picks)."""
    b.js(f"(function () {{ const s = document.getElementById({json.dumps(select_id)}); s.value = {json.dumps(value)};"
         " s.dispatchEvent(new Event('change', {bubbles: true})); })()")


def chosen_text(b, select_id):
    return b.js(f"(function () {{ const s = document.getElementById({json.dumps(select_id)});"
                " return s.options[s.selectedIndex].text; })()")


def new_team_project(b):
    """The panel's "New project" opens the dialog of /projects through the address, offering a
    colour of its own with its tile beside the picker; another colour picked changes the tile. The
    project opens with its toast, that colour and its description, and the panel lists it, still
    empty."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    press(b, ".menu a.side-link[href='/projects#new']")
    loaded(b, "location.pathname === '/projects'")
    modal(b, "new")
    check(focus_of(b, "field-project_name"), "the panel's New project opens its dialog with the focus in the name",
          b.js("document.activeElement.id || document.activeElement.tagName"))
    fill(b, "#field-project_name", TEAM)
    b.wait_for("!document.querySelector('[data-color-preview]').hidden")
    offered = b.js(COLOR_PREVIEW)
    check(len(offered["value"]) == 7 and offered["tile"] == "tile pc-" + offered["value"][1:]
          and offered["code"] == offered["value"] and offered["fg"].startswith("#"),
          "New project offers a colour of its own, its tile and code beside the picker", json.dumps(offered))
    b.js(f"(function () {{ const p = document.getElementById('field-project_color'); p.value = {json.dumps(TEAM_COLOR)};"
         " p.dispatchEvent(new Event('input', {bubbles: true})); })()")
    b.wait_for(f"document.querySelector('[data-color-preview] .tile').classList.contains('pc-{TEAM_COLOR[1:]}')")
    picked = b.js(COLOR_PREVIEW)
    check(picked["code"] == TEAM_COLOR and picked["fg"].startswith("#") and picked["bg"] != offered["bg"],
          "a colour picked changes the tile beside the picker", json.dumps(picked))
    fill(b, "#field-project_description", TEAM_TEXT)
    submitted(b, "dialog#new button.primary", "/^[/]projects[/][0-9]+$/.test(location.pathname)")
    page = b.js("({heading: document.querySelector('h1').textContent.trim(), subtitle: document.querySelector("
                f"'.subtitle').textContent, colour: (function () {{ const t = document.querySelector('.page-head .tile.pc-"
                f"{TEAM_COLOR[1:]}'); return t ? getComputedStyle(t).getPropertyValue('--pc-fg').trim() : ''; }})()}})")
    check(page["heading"] == TEAM and TEAM_TEXT in page["subtitle"] and page["colour"] == picked["fg"]
          and toast_text(b) == "Projekt vytvořen." and [TEAM, "0"] in b.js(PANEL),
          "the team project opens with its toast, colour and description, and the panel lists it",
          json.dumps([page, toast_text(b), b.js(PANEL)], ensure_ascii=False))
    errors.fresh(b)
    return int(b.js("location.pathname").rsplit("/", 1)[1])


def new_workflows(b, team):
    """"New workflow" on the project's page has the project chosen, on the overview the personal
    one; each comes back to its list with the toast."""
    press(b, ".page-actions [data-dialog=new]")
    modal(b, "new")
    chosen = b.js("document.getElementById('field-project_id').value")
    fill(b, "#field-name", RECEIPTS)
    submitted(b, "dialog#new button.primary")
    check(chosen == str(team) and b.js("location.pathname") == f"/projects/{team}" and names(b) == [RECEIPTS]
          and toast_text(b) == "Workflow vytvořeno.",
          "New workflow on the project's page: the project chosen, back to its list with the toast",
          json.dumps([chosen, b.js("location.href"), names(b), toast_text(b)], ensure_ascii=False))
    b.goto(base + "/")
    press(b, ".page-actions [data-dialog=new]")
    modal(b, "new")
    chosen = chosen_text(b, "field-project_id")
    fill(b, "#field-name", REPORT)
    click_outside(b)
    kept = b.js("document.getElementById('new').open && document.getElementById('field-name').value")
    check(kept == REPORT, "a click outside New workflow keeps it open with what was typed", json.dumps(kept))
    submitted(b, "dialog#new button.primary")
    projects = {name: row["project"] for name, row in by_name(b).items()}
    check(chosen == "Osobní" and b.js("location.pathname") == "/" and projects == {RECEIPTS: TEAM, REPORT: "Osobní"}
          and toast_text(b) == "Workflow vytvořeno.",
          "New workflow on the overview: the personal project chosen; both in the list with their projects",
          json.dumps([chosen, projects, toast_text(b)], ensure_ascii=False))
    errors.fresh(b)


def tag_on_its_page(b, name, tags):
    """The row's name opens its workflow, whose card Details saves the tags (text with commas)."""
    b.goto(base + "/")
    press(b, in_row(b, name, ".workflow-name"))
    loaded(b, "location.pathname.startsWith('/workflows/')")
    heading = b.js("document.querySelector('h1').textContent.trim()")
    fill(b, "#field-tags", tags)
    submitted(b, "form.form[action^='/workflows/'] button.primary")
    saved = b.js("document.getElementById('field-tags').value")
    check(heading == name and toast_text(b) == "Workflow uloženo." and set(saved.split(", ")) == set(tags.split(", ")),
          f"the tags of “{name}” saved on its page", json.dumps([heading, toast_text(b), saved], ensure_ascii=False))
    errors.fresh(b)
    return int(b.js("location.pathname").rsplit("/", 1)[1])


def window_ending_at_the_search(b, width):
    """A window just tall enough that, scrolled to the end of the page, the search stands 40 px
    under its top: a shorter list would end the page above that, so a jump would show. The
    position scrolled to."""
    b.viewport(width, 300)
    end, top = b.js("[document.documentElement.scrollHeight,"
                    " document.getElementById('filter-q').getBoundingClientRect().top + scrollY]")
    b.viewport(width, int(end - top + 40))
    b.js("window.scrollTo(0, document.documentElement.scrollHeight)")
    return b.js("scrollY")


def search_in_place(b, width):
    """With JavaScript the search filters the list in place (R7: neither case nor accents count,
    so the word without them finds the receipts), the page stays where it is scrolled to, the
    focus stays in the field, and the live region says the count."""
    b.viewport(width, HEIGHT)
    b.goto(base + "/")
    before = window_ending_at_the_search(b, width)
    b.js("window.walkedBefore = true")
    b.click("#filter-q")
    for letter in "uctenky":
        b.type_text(letter)
    until(b, f"location.search === '?q=uctenky' && {LIST_SETTLED}")
    until(b, "document.querySelector('[data-list-status]').textContent !== ''", timeout=2)
    after, shown = b.js("scrollY"), names(b)
    check(shown == [RECEIPTS] and b.js("window.walkedBefore === true"),
          f"the search “uctenky” finds “{RECEIPTS}” in place, without a new page ({width} px)",
          json.dumps(shown, ensure_ascii=False))
    check(b.js("document.activeElement.id") == "filter-q" and b.js("document.activeElement.value") == "uctenky",
          f"the focus stays in the search while the list changes ({width} px)",
          b.js("document.activeElement.id || document.activeElement.tagName"))
    check(before > 0 and after == before, f"the page stays where it was scrolled to ({width} px)",
          f"scrolled to {before}, then at {after}")
    status = b.js("document.querySelector('[data-list-status]').textContent")
    check(status == "1 workflow", f"the live region says the count ({width} px)", status)
    b.viewport(width, HEIGHT)
    errors.fresh(b)


def search_without_javascript(b, theme):
    """Without JavaScript the button Filter sends the search, and the answer is the filtered page."""
    b.viewport(WIDE, HEIGHT)
    b.scripts(False)
    b.goto(base + "/")
    button = b.js("(function () { const r = document.querySelector('.filter-button').getBoundingClientRect();"
                  " return r.width > 0 && r.height > 0; })()")
    if button:
        fill(b, "#filter-q", "uctenky")
        press(b, ".filter-button")
        loaded(b, "new URLSearchParams(location.search).get('q') === 'uctenky'")
    count = b.js("document.querySelector('[data-list-count]').textContent.trim()")
    check(button and names(b) == [RECEIPTS] and count == "1 workflow",
          f"no JS: the button Filter sends the search “uctenky”, which finds “{RECEIPTS}”",
          json.dumps([button, names(b), count], ensure_ascii=False))
    look(b, "no JS: the overview filtered by the search", "overview-filtered-nojs", theme, WIDE)
    b.scripts(True)


TAG_OPTIONS = "[...document.getElementById('filter-tag').options].map(o => o.value)"


def filter_by_project_and_tag(b, team):
    """The project and the tag filter the list in place; the tag select offers the tags of the
    project chosen. After a change of the project a tag the project has stays, one it does not
    have is dropped (All tags, gone from the address). Nothing matching: the empty state's "Clear
    filter" shows the whole list again."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    b.js("window.walkedBefore = true")
    personal = b.js("[...document.getElementById('filter-project').options].find(o => o.text === 'Osobní').value")
    choose(b, "filter-project", str(team))
    until(b, f"location.search === '?project={team}' && {LIST_SETTLED}")
    by_project, team_tags = names(b), b.js(TAG_OPTIONS)
    choose(b, "filter-project", "")
    until(b, f"location.search === '' && {LIST_SETTLED}")
    choose(b, "filter-tag", "report")
    until(b, f"location.search === '?tag=report' && {LIST_SETTLED}")
    by_tag = names(b)
    check(by_project == [RECEIPTS] and team_tags == ["", "e-mail", "faktury"] and by_tag == [REPORT]
          and b.js("window.walkedBefore === true"),
          "the project and the tag filter the list in place, the tag select offers the project's tags",
          json.dumps([by_project, team_tags, by_tag], ensure_ascii=False))
    choose(b, "filter-project", personal)
    until(b, f"location.search === '?project={personal}&tag=report' && {LIST_SETTLED}")
    kept = [names(b), b.js("document.getElementById('filter-tag').value")]
    choose(b, "filter-project", str(team))
    until(b, f"location.search === '?project={team}' && {LIST_SETTLED}")
    dropped = [names(b), b.js("document.getElementById('filter-tag').value"), b.js(TAG_OPTIONS)]
    check(kept == [[REPORT], "report"] and dropped == [[RECEIPTS], "", ["", "e-mail", "faktury"]],
          "after a change of the project the tag stays if the project has it, else All tags and out of the address",
          json.dumps([kept, dropped, b.js("location.search")], ensure_ascii=False))
    b.click("#filter-q")
    for letter in "zzz":
        b.type_text(letter)
    until(b, f"location.search === '?q=zzz&project={team}' && {LIST_SETTLED}")
    empty = b.js("(document.querySelector('.empty-title') || {textContent: ''}).textContent")
    if b.js("!!document.querySelector('.empty-action')"):
        b.js("window.walkedBefore = true")
        press(b, ".empty-action")
        loaded(b, "!window.walkedBefore")
    check(empty == "Nic neodpovídá filtru." and b.js("location.pathname + location.search") == "/"
          and sorted(names(b)) == sorted([RECEIPTS, REPORT]),
          "nothing matches the search in the project, and Clear filter shows the whole list",
          json.dumps([empty, b.js("location.href"), names(b)], ensure_ascii=False))
    errors.fresh(b)


def long_project_name_in_the_filter(b):
    """A project's name of 100 characters (the longest allowed) does not widen the project filter
    so much that the tag and the order go to a second row at 1440 px, nor the page at 520 px. The
    project comes and goes through the API, so the steps after this one find what they found
    before."""
    b.viewport(WIDE, HEIGHT)
    name = ("Dlouhý název projektu " * 5)[:100]
    created = b.js("fetch('/api/v1/projects', {method: 'POST', headers: {'X-Flowyard': '1',"
                   f" 'Content-Type': 'application/json'}}, body: JSON.stringify({{name: {json.dumps(name)}}})}})"
                   ".then(r => r.json()).then(j => j.id)")
    b.goto(base + "/")
    shape = b.js("""(function () {
      const middle = id => { const r = document.getElementById(id).getBoundingClientRect();
                             return Math.round(r.top + r.height / 2); };
      return {width: Math.round(document.getElementById('filter-project').getBoundingClientRect().width),
              rows: new Set(['filter-q', 'filter-project', 'filter-tag', 'filter-sort'].map(middle)).size,
              long: [...document.getElementById('filter-project').options].some(o => o.text.length === 100)};
    })()""")
    b.viewport(PHONE, HEIGHT)
    phone = b.js("[document.documentElement.scrollWidth, innerWidth,"
                 " Math.round(document.getElementById('filter-project').getBoundingClientRect().right)]")
    b.viewport(WIDE, HEIGHT)
    gone = b.js(f"fetch('/api/v1/projects/{created}', {{method: 'DELETE', headers: {{'X-Flowyard': '1'}}}})"
                ".then(r => r.status)")
    check(shape["long"] and shape["width"] <= 260 and shape["rows"] == 1 and gone == 204,
          "a project's name of 100 characters keeps the filters in one row (1440 px)", json.dumps([shape, gone]))
    check(phone[0] <= phone[1] and phone[2] <= phone[1],
          "a project's name of 100 characters does not widen the page (520 px)", json.dumps(phone))


def move_in_the_dialog(b, team):
    """The row's menu: Move to project… names the workflow in its dialog with its project chosen;
    the move comes back to the list with the toast, and the row and the panel say where it went."""
    b.goto(base + "/")
    row_menu(b, REPORT, "[data-dialog=move-workflow]")
    modal(b, "move-workflow")
    title = b.js("document.getElementById('move-workflow-title').textContent.trim()")
    chosen = chosen_text(b, "field-move-project")
    check(title == f"Přesunout „{REPORT}“ do projektu" and chosen == "Osobní",
          "Move to project… names the workflow, its project chosen", json.dumps([title, chosen], ensure_ascii=False))
    b.js(f"document.getElementById('field-move-project').value = '{team}'")
    submitted(b, "dialog#move-workflow button.primary")
    rows = by_name(b)
    check(b.js("location.pathname") == "/" and toast_text(b) == "Workflow přesunuto."
          and rows.get(REPORT, {}).get("project") == TEAM and [TEAM, "2"] in b.js(PANEL),
          "the move comes back to the list with the toast; the row and the panel show the new project",
          json.dumps([toast_text(b), rows, b.js(PANEL)], ensure_ascii=False))
    errors.fresh(b)


def duplicate_from_the_menu(b):
    """The row's menu: Duplicate makes "… (kopie)" in the same project with the same tags."""
    b.js("window.walkedBefore = true")
    row_menu(b, REPORT, "button[form^='duplicate-']")
    loaded(b, "!window.walkedBefore")
    rows = by_name(b)
    copy, source = rows.get(COPY, {}), rows.get(REPORT, {})
    check(toast_text(b) == "Workflow zduplikováno." and b.js("location.pathname") == "/"
          and copy.get("project") == TEAM and copy.get("tags") == source.get("tags") and len(rows) == 3,
          "Duplicate makes a copy in the same project with the same tags, back in the list with the toast",
          json.dumps([toast_text(b), rows], ensure_ascii=False))
    errors.fresh(b)


def delete_in_the_dialog(b):
    """The row's menu: Delete… asks with the name and the focus on Cancel; Escape closes it without
    deleting (a reload still lists the copy); the danger button deletes it."""
    row_menu(b, COPY, "[data-dialog=delete-workflow]")
    modal(b, "delete-workflow")
    title = b.js("document.getElementById('delete-workflow-title').textContent.trim()")
    on_cancel = b.js("document.activeElement.matches('dialog#delete-workflow [data-dialog-close]')")
    check(title == f"Smazat workflow „{COPY}“?" and on_cancel, "Delete… asks with the name, the focus on Cancel",
          json.dumps([title, on_cancel], ensure_ascii=False))
    closed = escape(b, "delete-workflow")
    b.js("new Promise(r => setTimeout(r, 100))")  # the close event, then the focus goes back
    back = b.js("document.activeElement.matches('[data-menu-button]')")
    still = COPY in names(b)
    b.js("window.walkedBefore = true")
    b.command("Page.reload")
    loaded(b, "!window.walkedBefore")
    check(closed and still and COPY in names(b) and back,
          "Escape closes the delete dialog without deleting (also after a reload), the focus back on ⋯",
          json.dumps([closed, still, names(b), back], ensure_ascii=False))
    row_menu(b, COPY, "[data-dialog=delete-workflow]")
    modal(b, "delete-workflow")
    click_outside(b)
    closed = b.js("!document.getElementById('delete-workflow').open")
    check(closed and COPY in names(b), "a click outside closes the delete dialog (a confirmation) without deleting",
          json.dumps([closed, names(b)], ensure_ascii=False))
    row_menu(b, COPY, "[data-dialog=delete-workflow]")
    modal(b, "delete-workflow")
    submitted(b, "dialog#delete-workflow button.danger")
    check(b.js("location.pathname") == "/" and toast_text(b) == "Workflow přesunuto do koše."
          and sorted(names(b)) == sorted([RECEIPTS, REPORT]),
          "the danger button deletes it, back in the list with the toast",
          json.dumps([b.js("location.href"), toast_text(b), names(b)], ensure_ascii=False))
    errors.fresh(b)


def open_the_detail(b):
    """The whole row opens the workflow's page (the owner, 28. 11.; plan 17, Task 5), its project's
    chip still the project: its name, project, versions, cards and tags."""
    b.goto(base + "/")
    press(b, in_row(b, RECEIPTS, "a.project-chip"))
    loaded(b, "location.pathname.startsWith('/projects/')")
    chip = b.js("location.pathname")
    b.goto(base + "/")
    # An open menu of a row stays above the next rows' menus and chips (review of plan 17, I-2).
    b.js("document.querySelectorAll('[data-walk]').forEach(e => e.removeAttribute('data-walk'));"
         " document.querySelector('.workflow-row:not(:last-child) [data-menu-button]').setAttribute('data-walk', '')")
    press(b, "[data-walk]")
    b.wait_for("document.querySelector(\"[data-menu-button][aria-expanded='true']\")")
    covered = b.js("""[...document.querySelectorAll('.more-menu:not([hidden]) .menu-item')].filter(item => {
      const r = item.getBoundingClientRect(), hit = document.elementFromPoint(r.right - 6, r.top + r.height / 2);
      return !hit || hit.closest('.more-menu') !== item.closest('.more-menu'); }).map(item => item.textContent.trim())""")
    b.key("Escape", "Escape", 27)
    check(covered == [], "an open menu of a row of the overview is above the next rows (review of plan 17, I-2)",
          json.dumps(covered, ensure_ascii=False))
    row = b.js(f"""(() => {{ const r = [...document.querySelectorAll('.workflow-row')].find(r =>
      r.querySelector('.workflow-name').textContent.trim() === {json.dumps(RECEIPTS)}).getBoundingClientRect();
      return [r.right - 220, r.top + r.height / 2, getComputedStyle(document.elementFromPoint(r.right - 220,
      r.top + r.height / 2)).cursor]; }})()""")
    b.click_at(row[0], row[1])
    loaded(b, "location.pathname.startsWith('/workflows/')")
    check(chip.startswith("/projects/") and row[2] == "pointer",
          "a click anywhere in a row of the overview opens its workflow (the hand over all of it), its project's"
          " chip opens the project (plan 17, Task 5)", json.dumps([chip, row]))
    page = b.js("""({heading: document.querySelector('h1').textContent.trim(),
      project: document.querySelector('.workflow-where .project-chip').textContent.trim(),
      pills: [...document.querySelectorAll('.workflow-where .env-pill')].map(e => e.textContent.trim()),
      cards: [...document.querySelectorAll('.card h2')].map(e => e.textContent.trim()),
      tags: document.getElementById('field-tags').value})""")
    check(page["heading"] == RECEIPTS and page["project"] == TEAM and page["pills"] == ["UAT v1 · vypnuto", "Produkce: nenasazeno"]
          and page["cards"] == ["Údaje", "Verze", "Editor"] and set(page["tags"].split(", ")) == {"faktury", "e-mail"},
          "a row's name opens the workflow's page with its project, versions, cards and tags",
          json.dumps(page, ensure_ascii=False))
    # The owner, 28. 11.: the hand over a tick box and its words, the arrow beside them (not the other way).
    cursors = b.js("""[...document.querySelectorAll('.check-line')].map(line => {
      const box = line.querySelector('input'), words = line.querySelector('span');
      return [box.disabled, getComputedStyle(box).cursor, getComputedStyle(words).cursor,
              Math.round(line.getBoundingClientRect().right - words.getBoundingClientRect().right)]; })""")
    check(cursors and all(cursor == ("default" if off else "pointer") and words == cursor and beyond <= 1
                          for off, cursor, words, beyond in cursors),
          "a tick box and its words show the hand (a disabled one the arrow), and the row ends with its words",
          json.dumps(cursors))
    errors.fresh(b)


def look_dialog(b, opener, dialog_id, label, name, theme, width):
    """Open the dialog with `opener` (a selector) or as it is, check it and close it with Escape.
    A click on its heading puts the dialog itself in focus, so the focus walk starts at its first
    control, the cross."""
    if opener:
        press(b, opener)
    modal(b, dialog_id)
    b.click(f"#{dialog_id}-title")
    look(b, label, name, theme, width)
    escape(b, dialog_id)


def looks_of_the_overview(b, theme, width, team, workflow):
    """The overview, the projects, a team project and a workflow's page, each with its dialogs."""
    b.viewport(width, HEIGHT)
    b.goto(base + "/")
    look(b, "the overview with workflows", "overview-list", theme, width)
    # the review of the GUI, 4. 12.: on a phone the search shows and the rest folds behind Filters; wide, all show
    folds = b.js("""(() => {
      const shown = (s) => !!document.querySelector(s).offsetParent;
      const before = {toggle: shown('label.filters-more'), tag: shown('#filter-tag'), search: shown('#filter-q')};
      document.querySelector('label.filters-more').click();
      const after = shown('#filter-tag');
      document.querySelector('#filters-more').checked = false;
      return {before, after};
    })()""")
    check(folds["before"]["search"] and (folds["before"]["toggle"] and not folds["before"]["tag"] and folds["after"]
                                         if width == PHONE else not folds["before"]["toggle"] and folds["before"]["tag"]),
          "the overview's filters: on a phone the search and Filters, which opens the rest; wide, all of them",
          json.dumps([width, folds]))
    look_dialog(b, ".page-actions [data-dialog=new]", "new", "the dialog New workflow", "dialog-new-workflow",
                theme, width)
    row_menu(b, RECEIPTS, "[data-dialog=move-workflow]", shot=f"row-menu-{theme}-{width}")
    look_dialog(b, None, "move-workflow", "a row's dialog Move to project", "dialog-move-row", theme, width)
    row_menu(b, RECEIPTS, "[data-dialog=delete-workflow]")
    look_dialog(b, None, "delete-workflow", "a row's dialog Delete workflow", "dialog-delete-row", theme, width)
    b.goto(base + "/projects")
    look(b, "the projects", "projects", theme, width)
    look_dialog(b, ".page-actions [data-dialog=new]", "new", "the dialog New project", "dialog-new-project",
                theme, width)
    b.goto(base + f"/projects/{team}")
    look(b, "a team project", "project", theme, width)
    look_dialog(b, ".page-actions [data-dialog=edit]", "edit", "the dialog Edit project", "dialog-edit-project",
                theme, width)
    look_dialog(b, ".page-actions [data-dialog=delete]", "delete", "the dialog Delete project (not empty)",
                "dialog-delete-project", theme, width)
    look_dialog(b, ".page-actions [data-dialog=secret-key]", "secret-key", "the dialog Vault key (the review of the GUI)",
                "dialog-secret-key", theme, width)
    b.goto(base + f"/workflows/{workflow}")
    look(b, "a workflow's page", "workflow", theme, width)
    look_dialog(b, ".page-actions [data-dialog=move]", "move", "the dialog Move to project", "dialog-move",
                theme, width)
    look_dialog(b, ".page-actions [data-dialog=delete]", "delete", "the dialog Delete workflow", "dialog-delete",
                theme, width)


def overview_and_projects(b):
    """An owner creates a team project and two workflows, filters them (search, project, tag),
    moves, duplicates and deletes through the menus and dialogs, and opens one; then the pages
    and dialogs in both themes at both widths."""
    team = new_team_project(b)
    new_workflows(b, team)
    receipts = tag_on_its_page(b, RECEIPTS, "faktury, e-mail")
    tag_on_its_page(b, REPORT, "report, chat")
    for width in (WIDE, PHONE):
        search_in_place(b, width)
    search_without_javascript(b, "dark")
    filter_by_project_and_tag(b, team)
    long_project_name_in_the_filter(b)
    move_in_the_dialog(b, team)
    duplicate_from_the_menu(b)
    delete_in_the_dialog(b)
    open_the_detail(b)
    for theme in ("dark", "light"):
        if theme == "light":
            b.viewport(WIDE, HEIGHT)
            press(b, THEME_SWITCH)
            loaded(b, "document.documentElement.dataset.theme === 'light'")
        for width in (WIDE, PHONE):
            looks_of_the_overview(b, theme, width, team, receipts)
    return team, receipts


# --- users, groups, the members of a project and API keys --------------------------------------

EDITOR = ("Eva Editorová", "eva@example.com", "eva-password-1")  # a member through the group
VIEWER = ("Vít Čtenář", "vit@example.com", "vit-password-1")  # a viewer of the team project
LEAVER = ("Dana Odchodová", "dana@example.com", "dana-password-1")  # deleted, her project taken over
VIEWER_PASSWORD = "vit-new-password-2"  # the one the owner sets in the dialog New password
GROUP, GROUP_TEXT = "Účetní", "Kdo zpracovává faktury."
SECOND_TEAM, SERVICE_KEY, OWN_KEY = "Marketing", "Grafana", "Zálohovací skript"
OWNER_NAME = "Olivia Owner"
# The accounts of Settings → Users by email: id, name, role and state as shown.
USERS = ("Object.fromEntries([...document.querySelectorAll('tr.user-row')].map(r => [r.querySelector('.cell-sub')"
         ".textContent.trim(), {id: +r.id.split('-')[1], name: r.querySelector('.user-name').textContent.trim(),"
         " role: r.cells[1].textContent.trim(), state: r.cells[3].textContent.trim()}]))")
# The members in the dialog Members of a project: name, kind and role (the chosen one or the badge).
MEMBERS = ("[...document.querySelectorAll('#members .member-row')].map(r => { const s = r.querySelector('select'),"
           " badge = r.querySelector('.badge'); return [r.querySelector('.member-name').textContent.trim(),"
           " r.querySelector('.member-kind').textContent.trim(),"
           " s ? s.options[s.selectedIndex].text : badge ? badge.textContent.trim() : null]; })")
# The rows of a table of keys by name: the cells between the name and the menu.
KEYS = ("Object.fromEntries([...document.querySelectorAll('tr.key-row')].map(r => [r.querySelector('.cell-strong')"
        ".textContent.trim(), [...r.cells].slice(1, -1).map(c => c.textContent.trim())]))")
# The usage log: key, owner, request and answer of each row, the newest first.
LOG = ("[...document.querySelectorAll('tr.log-row')].map(r => [...r.cells].slice(1, 5)"
       ".map(c => c.textContent.replace(/\\s+/g, ' ').trim()))")
# The key shown once on the page, the handle the address came with (app.js takes it out of the
# address at once), and whether the whole key is anywhere in the page.
SHOWN_KEY = ("(function () { const f = document.getElementById('new-key-value');"
             " return {key: f ? f.value : null, handle: new URL(performance.getEntriesByType('navigation')[0].name)"
             ".searchParams.get('key'), address: location.pathname + location.search}; })()")
# The card of the new key whole in the window.
CARD_SEEN = ("(function () { const c = document.getElementById('new-key-card'); if (!c) return false;"
             " const r = c.getBoundingClientRect(); return r.top >= -1 && r.bottom <= innerHeight + 1; })()")
CARD_PLACE = ("(function () { const c = document.getElementById('new-key-card'); const r = c && c.getBoundingClientRect();"
              " return {scrolled: scrollY, card: r && [Math.round(r.top), Math.round(r.bottom)], window: innerHeight}; })()")
# The focus on the heading of the new key's card (app.js), which a screen reader reads with the warning.
TITLE_FOCUSED = "document.activeElement && document.activeElement.id === 'new-key-card-title'"
GONE_NOTE = "Nový klíč už nejde znovu ukázat. Jestli ho nemáš uložený, odvolej ho a založ nový."
# The menu items of a row (menu-<key>) as shown.
MENU_ITEMS = "[...document.querySelectorAll('#menu-{key} .menu-item')].map(e => e.textContent.trim())"


def in_page(b, secret):
    return b.js(f"document.documentElement.outerHTML.includes({json.dumps(secret)})")


def table_menu(b, key, item=None, shot=None):
    """Open the menu ⋯ of the table row whose menu is menu-`key` (and shoot it as `shot`), then
    press its item `item` (a selector inside the menu)."""
    press(b, f"[aria-controls='menu-{key}']")
    b.wait_for(f"document.querySelector(\"[aria-controls='menu-{key}'][aria-expanded='true']\")")
    if shot:
        shoot(b, shot)
    if item:
        press(b, f"#menu-{key} {item}")


def add_users(b):
    """Add user opens its dialog with the focus in the name; each account comes back to the list
    with the toast, a member and active."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=users")
    focus, toasts = [], []
    for name, email, password in (EDITOR, VIEWER, LEAVER):
        press(b, ".card-head [data-dialog=add-user]")
        modal(b, "add-user")
        focus.append(b.js("document.activeElement.id"))
        fill(b, "#field-name", name)
        fill(b, "#field-email", email)
        fill(b, "#field-password", password)
        press(b, "dialog#add-user input[name=role][value=member]")
        submitted(b, "dialog#add-user button.primary")
        toasts.append(toast_text(b))
    users = b.js(USERS)
    shown = [[users.get(email, {}).get(what) for what in ("name", "role", "state")] for _, email, _ in
             (EDITOR, VIEWER, LEAVER)]
    check(focus == ["field-name"] * 3 and toasts == ["Uživatel přidán."] * 3
          and shown == [[EDITOR[0], "Člen", "Aktivní"], [VIEWER[0], "Člen", "Aktivní"], [LEAVER[0], "Člen", "Aktivní"]]
          and b.js("location.search") == "?section=users",
          "Add user: the focus in the name; each account in the list with the toast, a member and active",
          json.dumps([focus, toasts, shown], ensure_ascii=False))
    errors.fresh(b)
    return {email: users[email]["id"] for _, email, _ in (EDITOR, VIEWER, LEAVER)}


def new_group_with_a_member(b, people):
    """Without groups the empty state's New group opens its dialog; the group's card shows its
    description and the badge for keys of their own, and its dialog Members adds a person."""
    b.goto(base + "/settings?section=groups")
    empty = b.js("(document.querySelector('.empty-title') || {textContent: ''}).textContent")
    press(b, ".empty-action[data-dialog=new-group]")
    modal(b, "new-group")
    fill(b, "#field-name", GROUP)
    fill(b, "#field-description", GROUP_TEXT)
    press(b, "dialog#new-group input[name=may_have_api_keys]")
    submitted(b, "dialog#new-group button.primary")
    card = b.js("(function () { const c = document.querySelector('.group-card'); return c && {id: +c.id.split('-')[1],"
                " name: c.querySelector('h3').textContent.trim(), text: (c.querySelector('.group-description')"
                " || {textContent: ''}).textContent.trim(), count: c.querySelector('.group-meta span').textContent.trim(),"
                " keys: !!c.querySelector('.group-meta .badge')}; })()")
    check(empty == "Zatím tu není žádná skupina." and toast_text(b) == "Skupina založena." and card
          and [card["name"], card["text"], card["count"], card["keys"]] == [GROUP, GROUP_TEXT, "0 členů", True],
          "New group from the empty state: the card with its description and the badge for keys of their own",
          json.dumps([empty, toast_text(b), card], ensure_ascii=False))
    group = card["id"] if card else 0
    press(b, f"a[href='/settings?section=groups&group={group}#group-{group}-members']")  # its own address
    modal(b, f"group-{group}-members")
    choose(b, f"field-user_id-{group}", str(people[EDITOR[1]]))
    submitted(b, f"dialog#group-{group}-members .member-add button")
    shown = [came_back_open(b, f"group-{group}-members"), toast_in_dialog(b, f"group-{group}-members"),
             b.js(f"[...document.querySelectorAll('#group-{group}-members .member-name')].map(e => e.textContent)"),
             b.js(f"document.querySelector('#group-{group} .group-meta span').textContent.trim()")]
    escape(b, f"group-{group}-members")
    check(shown == [True, "Člen přidán do skupiny.", [EDITOR[0]], "1 člen"],
          "the group's Members adds a person and comes back open, the toast in it, the count on the card",
          json.dumps(shown, ensure_ascii=False))
    errors.fresh(b)
    return group


def toast_in_dialog(b, dialog_id):
    """The toast's words when it stands in the open dialog `dialog_id`, seen (nothing covers it)
    and announced from there; else what is wrong."""
    b.wait_for(TOAST_ANNOUNCED)
    b.wait_for(TOAST_STILL)
    # It stays: the focus the browser gives the dialog the address names is no reason to take it
    # away (review of plan 11, C1: it lies in the dialog's box, so it went within 0.3 s).
    time.sleep(1.2)
    toast = b.js(TOAST_STATE)
    inside = b.js(f"!!document.querySelector('#{dialog_id} [data-toast]:not(.is-leaving) + [data-toast-announce]')")
    if toast and toast["seen"] and toast["close"] and inside and toast["announced"] == toast["text"]:
        return toast["text"]
    return json.dumps([toast, inside], ensure_ascii=False)


def members_of_the_project(b, team, group, people):
    """The number of members in the project's head opens Members; the group joins as an editor and
    the viewer as a viewer (the default role), each time back in the open dialog with the toast in
    it (seen and announced, not dimmed behind the backdrop); its cross keeps the focus in the
    dialog."""
    b.goto(base + f"/projects/{team}")
    b.click("#filter-q")  # the list filtered in place: the link to the choice keeps the filter
    b.type_text("x")
    until(b, f"location.search === '?q=x' && {LIST_SETTLED}")
    link = b.js("document.querySelector('#members a[data-choices]').getAttribute('href')")
    check(link == f"/projects/{team}?q=x&members=1#members",
          "the link to the choice of New member keeps the list as filtered in place", link)
    b.goto(base + f"/projects/{team}")
    press(b, ".subtitle [data-dialog=members]")
    modal(b, "members")
    submitted(b, "#members a[data-choices]")  # the choice of every account and group: on its own address
    modal(b, "members")
    choose(b, "field-member", f"group-{group}")
    choose(b, "field-new-role", "editor")
    submitted(b, "dialog#members .member-add button[type=submit]")
    toast = [came_back_open(b, "members"), toast_in_dialog(b, "members")]
    if not toast[0]:
        press(b, ".subtitle [data-dialog=members]")
        modal(b, "members")
    choose(b, "field-member", f"user-{people[VIEWER[1]]}")
    default = b.js("document.getElementById('field-new-role').value")
    submitted(b, "dialog#members .member-add button[type=submit]")
    toast += [came_back_open(b, "members"), toast_in_dialog(b, "members")]
    shown = [toast, default, b.js(MEMBERS), b.js("location.hash"),
             b.js("document.querySelector('.subtitle [data-dialog=members]').textContent.trim()")]
    check(shown == [[True, "Člen přidán do projektu.", True, "Člen přidán do projektu."], "viewer",
                    [[OWNER_NAME, "Osoba (ty)", "Vlastník"], [VIEWER[0], "Osoba", "Čtenář"], [GROUP, "Skupina", "Editor"]],
                    "#members", "3 členové"],
          "Members adds the group as an editor and the viewer as a viewer, back in the open dialog with the toast in it",
          json.dumps(shown, ensure_ascii=False))
    closed = [False]
    if b.js("!!document.querySelector('#members:modal [data-toast-close]')"):
        press(b, "#members [data-toast-close]")
        closed = [until(b, "!document.querySelector('[data-toast]')"), b.js("document.getElementById('members').open"),
                  b.js("!!document.activeElement.closest('#members') && document.activeElement.tagName !== 'DIALOG'")]
    check(closed == [True, True, True], "the cross of the toast in the dialog closes it and keeps the focus in the dialog",
          json.dumps(closed))
    escape(b, "members")
    errors.fresh(b)


def key_once(b, shown, label):
    """After the key was shown (`shown`: SHOWN_KEY then): a reload shows it no more (app.js took the
    handle out of the address), and the address with the handle again only says that it cannot be
    shown again."""
    b.js("window.walkedBefore = true")
    b.command("Page.reload")
    loaded(b, "!window.walkedBefore")
    reloaded = [b.js("!!document.getElementById('new-key-value')"), in_page(b, shown["key"] or "-")]
    path = shown["address"].split("?")[0]
    b.goto(base + f"{path}?{'section=api&' if path == '/settings' else ''}key={shown['handle']}")
    again = [b.js("!!document.getElementById('new-key-value')"), in_page(b, shown["key"] or "-"),
             b.js("(document.querySelector('.notice[role=status]') || {textContent: ''}).textContent.trim()")]
    check(shown["handle"] and reloaded == [False, False] and again == [False, False, GONE_NOTE],
          label, json.dumps([shown["handle"], reloaded, again], ensure_ascii=False))


def service_key(b, theme):
    """Create service key: "Only selected" shows the areas (CSS :has()); without one the dialog
    comes back with the problem at the areas; with Workflows the key is shown once (with Copy),
    never in the address, and the list names its rights. Back from another page it is gone."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=api")
    press(b, ".card-head [data-dialog=new-key]")
    modal(b, "new-key")
    areas = "getComputedStyle(document.querySelector('dialog#new-key .key-scopes')).display !== 'none'"
    hidden = not b.js(areas)
    fill(b, "#field-key_name", SERVICE_KEY)
    press(b, "dialog#new-key input[name=mode][value=selected]")
    shown = b.js(areas)
    submitted(b, "dialog#new-key button.primary", "document.querySelector('.problems')")
    modal(b, "new-key")
    refused = [b.js("document.getElementById('field-key_name').value"),
               b.js("(document.querySelector('#field-scopes ~ .field-error, #field-scopes-error') || {textContent: ''})"
                    ".textContent.trim()"),
               b.js("!!document.querySelector(\".problems a[href='#field-scopes']\")"), b.js(areas)]
    check(hidden and shown and refused == [SERVICE_KEY, "Vyber aspoň jednu oblast.", True, True],
          "Only selected shows the areas; without one the dialog comes back with the name and the problem at them",
          json.dumps([hidden, shown, refused], ensure_ascii=False))
    press(b, "dialog#new-key input[name=scopes][value='workflows:read']")
    submitted(b, "dialog#new-key button.primary", "document.getElementById('new-key-value')")
    found = b.js(SHOWN_KEY)
    token, row = found["key"] or "", b.js(KEYS).get(SERVICE_KEY, [])
    check(token.startswith("fy_") and len(token) == 46 and found["address"] == "/settings?section=api"
          and b.js(CARD_SEEN) and b.js(TITLE_FOCUSED)
          and b.js("document.getElementById('new-key-card-title').textContent") == f"Nový klíč „{SERVICE_KEY}“"
          and row[:3] == ["Servisní: workflow", token[:9] + "…", "Aktivní"] and row[4] == "nikdy",
          "the service key is shown once in the window with its name and the focus on its heading, the address"
          " keeps no handle, the list names its rights",
          json.dumps([found, row, b.js(CARD_PLACE), b.js("document.activeElement.id")], ensure_ascii=False))
    look(b, "a service key shown once", "api-new-key", theme, WIDE)
    b.command("Browser.grantPermissions", permissions=["clipboardReadWrite", "clipboardSanitizedWrite"], origin=base)
    b.command("Emulation.setFocusEmulationEnabled", enabled=True)
    press(b, "[data-copy=new-key-value]")
    copied = [until(b, "document.querySelector('[data-copy-status]').textContent !== ''", timeout=3),
              b.js("document.querySelector('[data-copy-status]').textContent"),
              b.js("navigator.clipboard.readText()") == token]
    b.command("Emulation.setFocusEmulationEnabled", enabled=False)  # a page that is always looked at is never hidden
    check(copied == [True, "Zkopírováno", True], "Copy puts the key on the clipboard and says so", json.dumps(copied[:2]))
    b.js("document.querySelector(\"a.side-link[href='/']\").click()")
    loaded(b, "location.pathname === '/'")
    b.js("history.back()")
    loaded(b, "location.pathname === '/settings'")
    back = [b.js("!!document.getElementById('new-key-value')"), in_page(b, token)]
    check(back == [False, False], "back from another page the key is gone from the page", json.dumps(back))
    key_once(b, found, "a reload of Settings, API shows the service key no more, its handle again only says so")
    errors.fresh(b)
    return token


def own_key(b, theme):
    """On a phone My account's New key makes a key of one's own, shown once and then listed."""
    b.viewport(PHONE, HEIGHT)
    b.goto(base + "/account")
    press(b, "#api-keys [data-dialog=new-key]")
    modal(b, "new-key")
    focus = b.js("document.activeElement.id")
    fill(b, "#field-key_name", OWN_KEY)
    fill(b, "#field-key_password", PASSWORD)  # a key of one's own asks for the password (audit of 5. 12.)
    submitted(b, "dialog#new-key button.primary", "document.getElementById('new-key-value')")
    found = b.js(SHOWN_KEY)
    token, row = found["key"] or "", b.js(KEYS).get(OWN_KEY, [])
    check(focus == "field-key_name" and token.startswith("fy_") and found["address"] == "/account" and b.js(CARD_SEEN)
          and b.js(TITLE_FOCUSED) and row[:3] == ["všechno, co smíš", token[:9] + "…", "Aktivní"] and row[4] == "nikdy",
          "My account's New key shows the key of one's own once in the window, the focus on its heading, and"
          " lists it (520 px)",
          json.dumps([focus, found, row, b.js(CARD_PLACE), b.js("document.activeElement.id")], ensure_ascii=False))
    look(b, "a key of one's own shown once", "account-new-key", theme, PHONE)
    key_once(b, found, "a reload of My account shows the key no more, its handle again only says so")
    b.viewport(WIDE, HEIGHT)
    errors.fresh(b)
    return token


def requests_with_keys(service, own):
    """Requests as a script makes them (httpx, curl's way): the service key reads the workflows of
    the team project and nothing beyond its area; one's own key reads too; no key and a wrong one
    get the same 401 asking for Bearer; a write with a key is refused."""
    def call(method, path, key=None, **extra):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return httpx.request(method, base + path, headers=headers, timeout=10, **extra)

    def names_of(answer):
        return sorted(item["name"] for item in answer.json().get("items", []))

    listed = call("GET", "/api/v1/workflows", service)
    beyond = call("GET", "/api/v1/projects", service)
    mine = call("GET", "/api/v1/workflows", own)
    nobody, wrong = call("GET", "/api/v1/workflows"), call("GET", "/api/v1/workflows", "fy_" + "x" * 43)
    write = call("POST", "/api/v1/projects", service, json={"name": "Z klíče"})
    check(listed.status_code == 200 and names_of(listed) == sorted([RECEIPTS, REPORT]),
          "a request with the service key reads the workflows of the team project",
          json.dumps([listed.status_code, listed.text[:200]], ensure_ascii=False))
    check(beyond.status_code == 403 and beyond.json().get("missing_scope") == "projects:read",
          "the service key reads only its area: the projects answer 403", json.dumps([beyond.status_code, beyond.text]))
    check(mine.status_code == 200 and names_of(mine) == sorted([RECEIPTS, REPORT]),
          "a request with the key of one's own reads what its owner may", json.dumps([mine.status_code, mine.text[:200]]))
    check(nobody.status_code == wrong.status_code == 401 and nobody.text == wrong.text
          and nobody.headers.get("www-authenticate", "").startswith("Bearer")
          and wrong.headers.get("www-authenticate", "").startswith("Bearer"),
          "no key and a wrong key get the same 401 that asks for Bearer",
          json.dumps([nobody.status_code, wrong.status_code, dict(wrong.headers).get("www-authenticate")]))
    check(write.status_code == 403 and write.json() == {"error": "session_required"},
          "a write with a key is refused: keys only read", json.dumps([write.status_code, write.text]))


def usage_log(b):
    """Settings → Log → API log: every request with a key that exists, the newest first, with its
    key, owner, request and answer; a key's menu item Usage (Settings → API) shows only its own;
    the list of keys says when they were last used; the user and address filters."""
    b.viewport(WIDE, HEIGHT)
    want = [[SERVICE_KEY, "—", "POST /api/v1/projects", "403"], [OWN_KEY, OWNER_NAME, "GET /api/v1/workflows", "200"],
            [SERVICE_KEY, "—", "GET /api/v1/projects", "403"], [SERVICE_KEY, "—", "GET /api/v1/workflows", "200"]]
    rows = []
    for _ in range(20):  # the log is written after the answer has gone out
        b.goto(base + "/settings?section=log&log_kind=api#api-log")
        rows = b.js(LOG)
        if len(rows) >= len(want):
            break
        b.js("new Promise(r => setTimeout(r, 250))")
    b.goto(base + "/settings?section=api")
    keys = b.js(KEYS)
    check(rows == want and keys.get(SERVICE_KEY, ["", "", "", "", ""])[4] != "nikdy"
          and keys.get(OWN_KEY, ["", "", "", "", ""])[4] != "nikdy",
          "the API log lists each request with a key, the newest first; the list says when the keys were last used",
          json.dumps([rows, keys], ensure_ascii=False))
    key_id = b.js(f"[...document.querySelectorAll('tr.key-row')].find(r => r.querySelector('.cell-strong')"
                  f".textContent.trim() === {json.dumps(OWN_KEY)}).id.split('-')[1]")
    table_menu(b, f"key-{key_id}", "a.menu-item[href*='log_key']")
    loaded(b, f"location.search.includes('log_key={key_id}')")
    filtered = [b.js(LOG), b.js("document.getElementById('log-key').selectedOptions[0].text"), b.js("location.hash"),
                b.js("document.getElementById('api-log').getBoundingClientRect().top < innerHeight"),
                b.js("document.querySelector('.chip[aria-current=page]').getAttribute('href')")]
    check(filtered == [[want[1]], OWN_KEY, "#api-log", True, "/settings?section=log&log_kind=api"],
          "the key's menu item Usage opens the API log with only its requests, the filter set to it",
          json.dumps(filtered, ensure_ascii=False))
    b.goto(base + "/settings?section=log&log_kind=api")
    fill(b, "#log-user", "service")
    press(b, ".log-controls button[type=submit]")
    loaded(b, "location.search.includes('log_user=service')")
    service = b.js(LOG)
    check(service == [want[0], want[2], want[3]], "the API log shows only the service keys' requests when asked",
          json.dumps(service, ensure_ascii=False))
    errors.fresh(b)


def user_item(person, action):
    """The item of a row's menu in Settings → Users that opens the account's dialog `action`: a link
    to the page with that account's dialogs (I1)."""
    return f"a[href$='#user-{person}-{action}']"


# The menu button of the row the focus is on, and whether that row is in the window.
ROW_BUTTON = ("(function () { const e = document.activeElement, r = e && e.closest('tr');"
              " const box = r && r.getBoundingClientRect(); return {button: !!e && e.matches('[data-menu-button]'),"
              " row: r ? r.id : null, seen: !!box && box.top >= 0 && box.bottom <= innerHeight}; })()")


def new_password(b, people):
    """The row's menu: Set a new password… goes to the page with the account's dialogs and opens
    its dialog with the focus in the field; Escape gives the focus to the row's menu button with
    the row in the window, and the item opens the dialog again on the same page. The password is
    set with the toast that the account's sessions ended."""
    person = people[VIEWER[1]]
    b.goto(base + "/settings?section=users")
    table_menu(b, f"user-{person}", user_item(person, "password"))
    modal(b, f"user-{person}-password")
    focus, address = b.js("document.activeElement.id"), b.js("location.search")
    title = b.js(f"document.getElementById('user-{person}-password-title').textContent")
    escape(b, f"user-{person}-password")
    until(b, "document.activeElement && document.activeElement.matches('[data-menu-button]')", timeout=3)
    back = b.js(ROW_BUTTON)
    table_menu(b, f"user-{person}", user_item(person, "password"))
    modal(b, f"user-{person}-password")
    again = b.js("document.activeElement.id")
    fill(b, f"#field-password-{person}", VIEWER_PASSWORD)
    submitted(b, f"dialog#user-{person}-password button.primary")
    check(focus == again == f"field-password-{person}" and address == f"?section=users&user={person}"
          and back == {"button": True, "row": f"user-{person}", "seen": True}
          and title == f"Nové heslo pro „{VIEWER[0]}“"
          and toast_text(b) == "Heslo nastaveno. Uživatel byl všude odhlášen.",
          "the row's Set a new password…: the page with the account's dialogs, the dialog with the focus in the"
          " field; Escape back to the row's menu button; the toast after the save",
          json.dumps([focus, address, back, again, title, toast_text(b)], ensure_ascii=False))
    errors.fresh(b)


def project_of_the_leaver(b, people):
    """A second team project owned only by the person who will be deleted (set up through the API:
    the owner makes it, adds her as an owner and leaves it)."""
    leaver = people[LEAVER[1]]
    return b.js(f"""(async function () {{
      const send = (method, path, body) => fetch(path, {{method: method, headers: {{'X-Flowyard': '1',
        'Content-Type': 'application/json'}}, body: body && JSON.stringify(body)}});
      const project = await (await send('POST', '/api/v1/projects', {{name: {json.dumps(SECOND_TEAM)}}})).json();
      const members = (await (await send('GET', `/api/v1/projects/${{project.id}}/members`)).json()).items;
      await send('POST', `/api/v1/projects/${{project.id}}/members`, {{user_id: {leaver}, role: 'owner'}});
      await send('DELETE', `/api/v1/projects/${{project.id}}/members/${{members[0].id}}`);
      return project.id;
    }})()""")


def look_menu_dialog(b, key, dialog_id, label, name, theme, width):
    """A dialog that a row's menu (menu-`key`) opens through its address, checked as look_dialog does."""
    table_menu(b, key)
    look_dialog(b, f"#menu-{key} a[href$='#{dialog_id}']", dialog_id, label, name, theme, width)


def looks_of_the_users(b, theme, width, people, group, team):
    """Settings (Users, Groups, API), My account and the project's Members, each with its dialogs."""
    viewer, leaver = people[VIEWER[1]], people[LEAVER[1]]
    b.viewport(width, HEIGHT)
    b.goto(base + "/settings?section=users")
    look(b, "Settings, Users", "users", theme, width)
    table_menu(b, f"user-{viewer}", shot=f"users-menu-{theme}-{width}")
    b.key("Escape", "Escape", 27)
    look_dialog(b, ".card-head [data-dialog=add-user]", "add-user", "the dialog Add user", "dialog-add-user",
                theme, width)
    look_menu_dialog(b, f"user-{viewer}", f"user-{viewer}-password", "the dialog New password",
                     "dialog-user-password", theme, width)
    look_menu_dialog(b, f"user-{viewer}", f"user-{viewer}-disable", "the dialog Disable user", "dialog-user-disable",
                     theme, width)
    look_menu_dialog(b, f"user-{leaver}", f"user-{leaver}-delete", "the dialog Delete user (with a take-over)",
                     "dialog-user-delete", theme, width)
    b.goto(base + "/settings?section=groups")
    look(b, "Settings, Groups", "groups", theme, width)
    b.goto(base + f"/settings?section=groups&group={group}#group-{group}-members")
    look_dialog(b, None, f"group-{group}-members", "the group's dialog Members", "dialog-group-members", theme, width)
    b.goto(base + "/settings?section=api")
    look(b, "Settings, API with the usage log", "api", theme, width)
    look_dialog(b, ".card-head [data-dialog=new-key]", "new-key", "the dialog Create service key",
                "dialog-service-key", theme, width)
    b.goto(base + "/account")
    look(b, "My account with keys of one's own", "account-keys", theme, width)
    look_dialog(b, "#api-keys [data-dialog=new-key]", "new-key", "the dialog New key", "dialog-own-key", theme, width)
    b.goto(base + f"/projects/{team}")
    look_dialog(b, ".subtitle [data-dialog=members]", "members", "the project's dialog Members (an owner)",
                "dialog-members", theme, width)


def anchors_without_javascript(b, theme, width, people, group, team):
    """Without JavaScript each dialog is an address: the card it names stands in the page, in the
    window, and is the only one shown."""
    viewer, leaver = people[VIEWER[1]], people[LEAVER[1]]
    b.viewport(width, HEIGHT)
    b.scripts(False)
    for address, dialog_id, label, name in (
            (f"/settings?section=users&user={viewer}#user-{viewer}-password", f"user-{viewer}-password", "New password",
             "nojs-user-password"),
            (f"/settings?section=users&user={leaver}#user-{leaver}-delete", f"user-{leaver}-delete",
             "Delete user (with a take-over)",
             "nojs-user-delete"),
            (f"/settings?section=groups&group={group}#group-{group}-members", f"group-{group}-members",
             "the group's Members",
             "nojs-group-members"),
            ("/settings?section=api#new-key", "new-key", "Create service key", "nojs-service-key"),
            ("/account#new-key", "new-key", "New key", "nojs-own-key"),
            (f"/projects/{team}#members", "members", "the project's Members", "nojs-members")):
        b.goto(base + address)
        state = b.js(f"""(function () {{
          const shown = [...document.querySelectorAll('dialog')].filter(d => getComputedStyle(d).display !== 'none');
          const r = document.getElementById({json.dumps(dialog_id)}).getBoundingClientRect();
          return {{shown: shown.map(d => d.id), seen: r.height > 0 && r.top >= 0 && r.top < innerHeight}};
        }})()""")
        check(state == {"shown": [dialog_id], "seen": True},
              f"no JS: the address #{dialog_id} shows the card {label} in the window ({width} px)", json.dumps(state))
        look(b, f"no JS: the card {label}", name, theme, width)
    b.scripts(True)


def delete_with_take_over(b, people, second):
    """Delete… of a person who alone owns a team project names it in the question; after the
    delete nobody owns it (design of admins, P2: the owner of the instance manages it without
    becoming its owner), and the toast says so."""
    leaver = people[LEAVER[1]]
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=users")
    table_menu(b, f"user-{leaver}", user_item(leaver, "delete"))
    modal(b, f"user-{leaver}-delete")
    note = b.js(f"(document.querySelector('#user-{leaver}-delete .dialog-takeover') || {{textContent: ''}})"
                ".textContent.trim()")
    submitted(b, f"dialog#user-{leaver}-delete button.danger")
    toast, gone = toast_text(b), LEAVER[1] not in b.js(USERS)
    b.goto(base + f"/projects/{second}#members")
    modal(b, "members")
    members = b.js(MEMBERS)
    check(note == f"Jeho týmové projekty, které nikdo jiný nevlastní, zůstanou bez vlastníka: {SECOND_TEAM}. "
                  "Přidej ho v Oprávněních každého z nich."
          and toast == "Uživatel smazán. Jeho týmové projekty, které nikdo jiný nevlastnil, teď nemají vlastníka; "
                       "přidej ho v Oprávněních projektu."
          and gone and members == [],
          "Delete… names the project left without an owner; after it nobody owns the project, and the toast says so",
          json.dumps([note, toast, gone, members], ensure_ascii=False))
    escape(b, "members")
    errors.fresh(b)


def viewer_signs_in(v, people):
    """The viewer's own browser: the first password no longer works, the one the owner set does."""
    v.command("Network.setExtraHTTPHeaders", headers={"Accept-Language": "cs-CZ,cs;q=0.9"})
    v.goto(base + "/login")
    sign_in(v, VIEWER[1], VIEWER[2], "document.querySelector('.problems')")
    refused = "Nesprávný e-mail nebo heslo." in text(v)
    sign_in(v, VIEWER[1], VIEWER_PASSWORD)
    role = v.js("document.querySelector('.account-role').textContent.trim()")
    settings = v.js("!!document.querySelector(\"a.side-link[href='/settings']\")")
    check(refused and role == "Člen" and not settings,
          "the viewer signs in with the password the owner set (not the first one); no Settings in the panel",
          json.dumps([refused, role, settings], ensure_ascii=False))
    errors.fresh(v)


def viewer_sees_no_changes(v, team, workflow):
    """A viewer of the team project: the rows' menus only open, the project's page has no actions,
    its Members only names the roles, and the workflow's page only shows it."""
    v.viewport(WIDE, HEIGHT)
    v.goto(base + "/")
    rows = sorted(names(v))
    menus = v.js("[...document.querySelectorAll('.workflow-row .more-menu')].map(m => [...m.querySelectorAll("
                 "'.menu-item')].map(e => e.textContent.trim()))")
    check(rows == sorted([RECEIPTS, REPORT]) and menus == [["Otevřít"], ["Otevřít"]],
          "the viewer's overview lists the team project's workflows, their menus only open",
          json.dumps([rows, menus], ensure_ascii=False))
    v.goto(base + f"/projects/{team}")
    page = v.js("({actions: document.querySelectorAll(" + OTHER_ACTIONS + ").length,"
                " permissions: document.querySelectorAll('.page-actions [data-dialog=members]').length,"
                " dialogs: [...document.querySelectorAll('dialog')].map(d => d.id)})")
    press(v, ".subtitle [data-dialog=members]")
    modal(v, "members")
    members = v.js(MEMBERS)
    forms = v.js("document.querySelectorAll(\"#members form:not([method=dialog])\").length")
    escape(v, "members")
    press(v, ".page-actions [data-dialog=variables]")  # every member reads the variables (plan 36), without a form
    modal(v, "variables")
    forms += v.js("document.querySelectorAll(\"#variables form:not([method=dialog])\").length")
    escape(v, "variables")
    check(page == {"actions": 1, "permissions": 1, "dialogs": ["members", "variables"]} and forms == 0
          and members == [[OWNER_NAME, "Osoba", "Vlastník"], [VIEWER[0], "Osoba (ty)", "Čtenář"],
                          [GROUP, "Skupina", "Editor"]],
          "the viewer's project page has Permissions and Variables, which name the roles and the values without a form",
          json.dumps([page, members, forms], ensure_ascii=False))
    v.goto(base + f"/workflows/{workflow}")
    v.wait_for("!!document.querySelector('.editor-preview')")  # mounted once the editor's texts are there
    shown = v.js("({actions: document.querySelectorAll(" + OTHER_ACTIONS + ").length,"
                 " fields: document.querySelectorAll('main input:not([type=hidden]):not(#export input), main textarea,"
                 " main select:not(.runs-filters select)').length,"  # the runs' filter and Export's choice change nothing
                 " forms: document.querySelectorAll(\"main form[method=post]\").length,"
                 " preview: !!document.querySelector('.editor-preview'),"
                 " open: !!document.querySelector(\"a[href$='/editor']\")})")
    check(shown == {"actions": 0, "fields": 0, "forms": 0, "preview": True, "open": True},
          "the viewer's workflow page shows it and its flow without an action but Permissions and Open editor, a field or a form",
          json.dumps(shown, ensure_ascii=False))
    v.goto(base + f"/workflows/{workflow}/editor")
    v.wait_for("!!document.querySelector('.editor-canvas .vue-flow__pane')")
    v.click(".editor-canvas .vue-flow__pane")
    editor = v.js("({saves: document.querySelectorAll('[data-save], [data-save-menu], [data-undo], [data-redo], [data-tidy]').length,"
                  " add: document.querySelectorAll('[data-add-step]').length,"
                  " badge: (document.querySelector('.editor-tools .badge') || {}).textContent || '',"
                  " store: !!document.querySelector('.store')})")
    check(editor == {"saves": 0, "add": 0, "badge": "Jen ke čtení", "store": False},
          "the viewer's editor is read only: no Save, Undo, Redo or Tidy up, no Add, Steps do not open (review of plan 09, M12)",
          json.dumps(editor, ensure_ascii=False))
    connected = _in_the_database(lambda db: _a_flow_with_a_connection(db, team, disabled=True))
    try:
        v.goto(base + f"/workflows/{connected}/editor")
        v.wait_for(f"{EDGES} === 1")
        v.click_at(*v.js(EDGE_MIDDLE))
        time.sleep(0.4)  # what a click would show has shown by now
        seen = v.js(f"({{off: {EDGE_OFF}, toolbar: {TOOLBAR}}})")
        time.sleep(0.8)  # the editor's check of what misses (600 ms after it opens, plan 57) answers before it goes
    finally:
        _in_the_database(lambda db: _gone_for_good(db, connected))
    check(seen == {"off": True, "toolbar": False},
          "the viewer's editor draws a turned-off connection dashed and shows no toolbar (design of the editor, E7)",
          json.dumps(seen))
    errors.fresh(v)


def looks_of_the_viewer(v, theme, width, team, workflow):
    v.viewport(width, HEIGHT)
    v.goto(base + "/")
    look(v, "the viewer's overview", "viewer-overview", theme, width)
    v.goto(base + f"/projects/{team}")
    look(v, "the viewer's project page", "viewer-project", theme, width)
    look_dialog(v, ".subtitle [data-dialog=members]", "members", "the viewer's dialog Members", "viewer-members",
                theme, width)
    v.goto(base + f"/workflows/{workflow}")
    look(v, "the viewer's workflow page", "viewer-workflow", theme, width)


def disable_the_viewer(b, v, people):
    """Disable… of the viewer: the toast and the state Disabled; the viewer's next page is the
    sign-in page (the sessions ended), and signing in is refused."""
    viewer = people[VIEWER[1]]
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=users")
    table_menu(b, f"user-{viewer}", user_item(viewer, "disable"))
    modal(b, f"user-{viewer}-disable")
    submitted(b, f"dialog#user-{viewer}-disable button.danger")
    toast, state = toast_text(b), b.js(USERS).get(VIEWER[1], {}).get("state")
    menu = b.js(MENU_ITEMS.replace("{key}", f"user-{viewer}"))
    v.goto(base + "/")
    ended, refused = v.js("location.pathname"), False
    if ended == "/login":
        sign_in(v, VIEWER[1], VIEWER_PASSWORD, "document.querySelector('.problems') || location.pathname === '/'")
        refused = "Nesprávný e-mail nebo heslo." in text(v)
    check(toast == "Uživatel zakázán." and state == "Zakázaný" and "Povolit" in menu and ended == "/login" and refused,
          "Disable…: the toast, the state and Enable in the menu; the viewer's session ended and sign-in is refused",
          json.dumps([toast, state, menu, ended, refused], ensure_ascii=False))
    errors.fresh(b)
    errors.fresh(v)


# Each name and email of Settings → Users on one line (a column of actions too wide squeezes them).
ONE_LINE = ("[...document.querySelectorAll('tr.user-row .user-name, tr.user-row .cell-sub')].filter(e => {"
            " const r = document.createRange(); r.selectNodeContents(e); return r.getClientRects().length > 1; })"
            ".map(e => e.textContent)")


def users_without_javascript(b, theme, people):
    """Without JavaScript the rows' actions stand in the rows as buttons: at 1440 px in a column
    that leaves the names and emails on one line, on a phone under each row; Enable enables the
    account again, with the toast in the page."""
    viewer = people[VIEWER[1]]
    b.scripts(False)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=users")
    look(b, "no JS: Settings, Users with the rows' actions", "users-nojs", theme, WIDE)
    squeezed = b.js(ONE_LINE)
    check(squeezed == [], "no JS: the rows' actions leave each name and email on one line (1440 px)",
          json.dumps(squeezed, ensure_ascii=False))
    b.viewport(PHONE, HEIGHT)
    look(b, "no JS: Settings, Users with the rows' actions", "users-nojs", theme, PHONE)
    button = f"#user-{viewer} .row-actions button[form=user-{viewer}-enable]"
    found = b.js(f"!!document.querySelector({json.dumps(button)})")
    if found:
        submitted(b, button, "location.search.includes('saved=user_enabled')")
    shown = [found, toast_text(b), b.js(USERS).get(VIEWER[1], {}).get("state")]
    check(shown == [True, "Uživatel povolen.", "Aktivní"],
          "no JS: the row's button Enable enables the account, the toast in the page", json.dumps(shown, ensure_ascii=False))
    b.scripts(True)


def users_groups_and_keys(b, team, workflow):
    """The owner adds people and a group, gives the group and a viewer roles in the team project,
    makes a service key and a key of her own, uses them from a script and reads the usage log,
    sets a password; the pages and dialogs in both themes at both widths, without JavaScript
    through the addresses; a delete with a take-over; then the viewer in a browser of their own,
    disabled at the end and enabled again without JavaScript."""
    people = add_users(b)
    group = new_group_with_a_member(b, people)
    members_of_the_project(b, team, group, people)
    service = service_key(b, "light")
    own = own_key(b, "light")
    requests_with_keys(service, own)
    usage_log(b)
    new_password(b, people)
    second = project_of_the_leaver(b, people)
    for theme in ("light", "dark"):
        if theme == "dark":
            b.viewport(WIDE, HEIGHT)
            press(b, THEME_SWITCH)
            loaded(b, "document.documentElement.dataset.theme === 'dark'")
        for width in (WIDE, PHONE):
            looks_of_the_users(b, theme, width, people, group, team)
    for width in (WIDE, PHONE):
        anchors_without_javascript(b, "dark", width, people, group, team)
    delete_with_take_over(b, people, second)
    v = Browser(1280, 860)
    browsers.append(v)
    viewer_signs_in(v, people)
    viewer_sees_no_changes(v, team, workflow)
    for theme in ("dark", "light"):
        if theme == "light":
            v.viewport(WIDE, HEIGHT)
            press(v, THEME_SWITCH)
            loaded(v, "document.documentElement.dataset.theme === 'light'")
        for width in (WIDE, PHONE):
            looks_of_the_viewer(v, theme, width, team, workflow)
    disable_the_viewer(b, v, people)
    users_without_javascript(b, "dark", people)



LOG_SECRET = "walkthrough-secret-7"
LOG_LINES = "[...document.querySelectorAll('.log-line')].map(line => line.textContent)"
LOG_AT_BOTTOM = "(() => { const v = document.getElementById('log-view'); return v.scrollTop + v.clientHeight >= v.scrollHeight - 2; })()"


def secret_in_the_log():
    """A line with a password, as a library's error message could write it (the walk-through runs
    next to the server, in its data folder)."""
    path = Path(os.environ["FLOWYARD_DATA_DIR"]) / "logs" / "flowyard.log"
    with path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"2026-11-27 12:00:00,000 ERROR   flowyard.walkthrough: the directory refused password={LOG_SECRET}\n")


def the_log(b, theme):
    """Settings → Log: the end of the file with the secret hidden, the box at its newest line, the
    masked download, the level and the number of lines from the form, the rotation saved in place."""
    b.viewport(WIDE, HEIGHT)
    secret_in_the_log()
    b.goto(base + "/settings?section=log")
    lines = b.js(LOG_LINES)
    check(len(lines) > 1 and any("password=***" in line for line in lines) and not any(LOG_SECRET in line for line in lines)
          and b.js(LOG_AT_BOTTOM), "Settings → Log shows the end of the log with the password hidden, the box at its newest line",
          json.dumps(lines[-3:], ensure_ascii=False))
    download = b.js("fetch(document.querySelector('a[href^=\"/settings/log/download\"]').href).then(r => r.text()"
                    f".then(t => [r.headers.get('content-disposition'), t.includes({json.dumps(LOG_SECRET)}), t.includes('password=***')]))")
    check(download == ['attachment; filename="flowyard.log"', False, True], "the download of the log is the whole file, masked",
          json.dumps(download))
    fill(b, "#log-lines", "100")
    fill(b, "#log-level", "ERROR")
    press(b, ".log-controls button[type=submit]")
    loaded(b, "location.search.includes('log_level=ERROR')")
    shown = [b.js("document.getElementById('log-lines').value"), b.js("document.getElementById('log-level').value"),
             b.js("[...document.querySelectorAll('.log-line')].every(line => line.classList.contains('error'))")]
    check(shown == ["100", "ERROR", True], "the level and the number of lines come from the form and stay chosen",
          json.dumps(shown))
    b.js("document.getElementById('rotation').scrollIntoView({block: 'center'})")
    fill(b, "#field-rotation-at", "12")
    fill(b, "#field-rotation-backups", "4")
    press(b, "#rotation button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    b.js("new Promise(r => setTimeout(r, 300))")
    saved = [b.js("document.getElementById('field-rotation-at').value"), b.js("document.getElementById('field-rotation-backups').value"),
             b.js("(() => { const r = document.getElementById('rotation').getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; })()")]
    check(saved == ["12", "4", True], "the rotation is saved and the page stays at its card", json.dumps(saved))
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        b.goto(base + "/settings?section=log")
        if width == PHONE:
            whole = [b.js("[...document.querySelectorAll('.log-line')].every(l => getComputedStyle(l).whiteSpace === 'pre')"),
                     b.js("(() => { const v = document.getElementById('log-view'); return v.scrollWidth > v.clientWidth; })()")]
            check(whole == [True, True], "on a phone the log's lines stay whole and its box scrolls sideways",
                  json.dumps(whole))
        look(b, "Settings → Log", "log", theme, width)
        b.goto(base + "/settings?section=log&log_kind=api")
        look(b, "Settings → Log → API log", "api-log", theme, width)


def a_new_release():
    """The last check found 9.9.0 (the walk-through never asks GitHub): written into the server's database."""
    from flowyard import instance_settings, updates
    from flowyard.config import load_settings
    from flowyard.db import Database

    database = Database(load_settings().database_url)
    notes = "### ✨ Features\n- Add **any colour** for a project\n\n### 🐛 Fixes\n- Keep the place after a save (#42)"
    try:
        with database.session() as db:
            instance_settings.set(db, updates.LATEST_KEY, "9.9.0")
            instance_settings.set(db, updates.LATEST_URL_KEY, "https://github.com/SpeeDFireCZE/flowyard/releases/tag/v9.9.0")
            instance_settings.set(db, updates.RELEASES_KEY, json.dumps({"releases": [
                {"version": "9.9.0", "url": "https://github.com/SpeeDFireCZE/flowyard/releases/tag/v9.9.0",
                 "published_at": "2026-11-27T08:00:00Z", "body": notes}], "more": ""}))
            db.commit()
    finally:
        database.dispose()


def the_updates(b, theme):
    """A newer release: the button at the foot of the side panel opens its notes, with "Update and
    restart" or the reason it cannot run here (this checkout follows no branch); Settings → Updates."""
    a_new_release()
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    button = b.js("document.querySelector('.sidebar-foot .version-new')?.textContent.trim() || ''")
    if not button:
        check(False, "a newer release puts a button in the side panel", "no .version-new at the foot of the panel")
        return
    press(b, ".sidebar-foot .version-new")
    b.wait_for("document.getElementById('update-dialog').open")
    window = [b.js("document.querySelector('#update-dialog .notes h4')?.textContent || ''"),
              b.js("!!document.querySelector('#update-dialog .notes strong')"),
              b.js("(!!document.querySelector('#update-dialog form[action=\"/settings/update\"]'))"
                   " !== (!!document.querySelector('#update-dialog .notice'))")]
    check("9.9.0" in button and window == ["✨ Features", True, True],
          "a newer release puts a button in the side panel; its window has the notes and either the update or the reason",
          json.dumps([button, window], ensure_ascii=False))
    escape(b, "update-dialog")
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        b.goto(base + "/")
        if width == PHONE:
            open_menu(b)  # on a phone the button is in the menu
        look_dialog(b, ".sidebar-foot .version-new", "update-dialog", "the window of a new release", "new-release",
                    theme, width)
        b.goto(base + "/settings?section=updates")
        look(b, "Settings → Updates", "updates", theme, width)
    b.viewport(WIDE, HEIGHT)



def tick_whole_project(b):
    """The New credential form's checkbox For the whole project (plan 24: not ticked by default)."""
    b.js("(function () { const box = document.querySelector('#new [data-whole-project]');"
         " if (!box.checked) { box.checked = true; box.dispatchEvent(new Event('change')); } })()")


def _secret_box():
    """The server's box of credentials' values (its key from the same settings as the server's)."""
    from flowyard.config import load_settings
    from flowyard.secret_box import SecretBox

    return SecretBox(load_settings().encryption_key)


def _in_the_database(work):
    """Run `work(db)` on the server's database (the walk-through runs beside the server)."""
    from flowyard.config import load_settings
    from flowyard.db import Database

    database = Database(load_settings().database_url)
    try:
        with database.session() as db:
            found = work(db)
            db.commit()
            return found
    finally:
        database.dispose()


def _an_ownerless_project(db):
    """Olivia founds "Nobody's", with one workflow, and leaves it: no owner but her as an owner of
    the instance (design of admins, P2) - in All workflows, not in Mine."""
    from sqlalchemy import delete, select

    from flowyard import projects, workflows
    from flowyard.models import ProjectMember, User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    project = projects.create_team(db, owner, name="Nobody's", color="#c2a2ff", description="")
    flow = workflows.create(db, owner, name="Orphan flow", project_id=project.id)
    workflows.create(db, owner, name="Orphan sibling", project_id=project.id)  # what a key on one workflow must not read
    db.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id))
    return project.id, flow.id


def _a_key_on_one_workflow(db, workflow_id):
    from sqlalchemy import select

    from flowyard import api_keys
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    return api_keys.create_service(db, owner, name="One flow", scopes=["*"], workflow_ids=[workflow_id])[1]


def _to_the_trash(db, workflow_id):
    from sqlalchemy import select

    from flowyard import workflows
    from flowyard.models import User

    workflows.delete(db, db.scalar(select(User).where(User.email == EMAIL)), workflow_id)


ROW_NAMES = "[...document.querySelectorAll('li.workflow-row a.workflow-name')].map(a => a.textContent.trim())"
# The actions of a page's head but Permissions, which everybody who sees the page reads (W4).
# Runs and Insights in a workflow's head are no action of the reader's: they open pages (plan 17).
OTHER_ACTIONS = json.dumps(".page-actions button:not([data-dialog=members]):not([data-dialog=permissions])"
                           ":not([data-dialog=runs-window]):not([data-dialog=export]), "  # Runs (plan 28b), Export
                           # (plan 58): a reader's too
                           ".page-actions a:not([href='#members']):not([href='#permissions']):not([href*='runs=1'])"
                           ":not([href^='/insights'])")


def _enter_in_the_filter(b):
    """Review M3: Enter in the selection's filter filters and makes no key; a reader of the screen
    hears how many rows are left."""
    b.goto(base + "/settings?section=api")
    keys_before = b.js("document.querySelectorAll('tr.key-row').length")
    press(b, "[data-dialog='new-key']")
    modal(b, "new-key")
    b.js("document.querySelector('#new-key input[name=key_name]').value = 'Enter key'")
    b.js("(function () { const r = document.querySelector('#new-key input[name=mode][value=selected]');"
         " r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true})); })()")
    b.js("document.querySelector('#new-key input[name=scopes][value=\"workflows:read\"]').checked = true")
    b.js("window.flowyardStayed = true")  # gone if the form was sent (a new page)
    b.js("document.querySelector('#new-key .selection-filter').focus()")
    focused = b.js("document.activeElement.classList.contains('selection-filter')")
    b.type_text("orphan")
    b.command("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13,
              nativeVirtualKeyCode=13, text="\r")  # with its text: a real Enter, which would send a form
    b.command("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13,
              nativeVirtualKeyCode=13)
    until(b, "!window.flowyardStayed || (document.querySelector('#new-key [role=status]') || {}).textContent !== ''")
    shown = b.js("[...document.querySelectorAll('#new-key .selection-list li')].filter(e => !e.hidden)"
                 ".map(e => e.dataset.filterText || '').length")
    said = b.js("(document.querySelector('#new-key [role=status]') || {}).textContent || ''")
    still = b.js("window.flowyardStayed === true && document.getElementById('new-key').open")
    escape(b, "new-key")
    b.goto(base + "/settings?section=api")
    check(focused and still and shown >= 1 and str(shown) in said
          and b.js("document.querySelectorAll('tr.key-row').length") == keys_before,
          "Enter in the selection's filter only filters, and the count is said",
          json.dumps([focused, still, shown, said], ensure_ascii=False))


def admins_keys_and_trash(b):
    """Design of admins (P2-P4), of the key selection (K1-K5) and of the trash (T1-T7) in the
    browser: Mine leaves out a project nobody owns, whose page says so; a key limited to one
    workflow reads only it; the key dialogs offer the selection; a workflow goes to the trash and
    comes back from it."""
    project_id, flow_id = _in_the_database(_an_ownerless_project)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    everything = b.js(ROW_NAMES)
    choose(b, "filter-mine", "1")
    until(b, f"location.search === '?mine=1' && {LIST_SETTLED}")
    mine = b.js(ROW_NAMES)
    check("Orphan flow" in everything and "Orphan flow" not in mine and b.js("document.getElementById('filter-mine').value") == "1",
          "Mine leaves out the workflows of a project the owner of the instance does not own",
          json.dumps([everything, mine], ensure_ascii=False))
    b.goto(base + f"/projects/{project_id}")
    check(bool(b.js("!!document.querySelector('.project-ownerless')")),
          "a project without an owner says so on its page", "")
    token = _in_the_database(lambda db: _a_key_on_one_workflow(db, flow_id))
    read = httpx.get(base + "/api/v1/workflows", headers={"Authorization": f"Bearer {token}"}, timeout=10)
    check(sorted(item["name"] for item in read.json().get("items", [])) == ["Orphan flow"],
          "a key limited to one workflow reads only that one", read.text[:300])
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        b.goto(base + "/settings?section=api")
        b.js("document.querySelector('#new-key input[name=mode][value=selected]').checked = true")
        look_dialog(b, "[data-dialog='new-key']", "new-key", "a service key's dialog with the selection", "key-selection",
                    b.js("document.documentElement.dataset.theme"), width)
    b.viewport(WIDE, HEIGHT)
    _enter_in_the_filter(b)
    _in_the_database(lambda db: _to_the_trash(db, flow_id))
    b.goto(base + "/settings?section=trash")
    listed = b.js("[...document.querySelectorAll('tr.trash-row .cell-strong')].map(e => e.textContent.trim())")
    press(b, f"#trash-workflow-{flow_id} form button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    after = b.js("[...document.querySelectorAll('tr.trash-row .cell-strong')].map(e => e.textContent.trim())")
    check("Orphan flow" in listed and "Orphan flow" not in after and len(after) == len(listed) - 1,
          "a deleted workflow is in the trash (with what the walk-through deleted before) and comes back from it",
          json.dumps([listed, after], ensure_ascii=False))
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        _in_the_database(lambda db: _to_the_trash(db, flow_id))
        b.goto(base + "/settings?section=trash")
        look(b, "Settings → Trash", "trash", b.js("document.documentElement.dataset.theme"), width)
        b.js(f"document.querySelector('#trash-workflow-{flow_id} form').submit()")
        loaded(b, "!!document.querySelector('[data-toast]')")
    b.viewport(WIDE, HEIGHT)
    errors.fresh(b)

def _a_workflow_for_wanda(db):
    """Olivia founds "Shared" with two workflows; Wanda, a member with no role in it, signs in with
    a password (design of roles and workflow permissions, W3, W4)."""
    from sqlalchemy import select

    from flowyard import accounts, projects, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    wanda = User(email="wanda@example.com", name="Wanda", instance_role="member",
                 password_hash=accounts.hash_password(PASSWORD))
    db.add(wanda)
    db.flush()
    projects.ensure_personal_project(db, wanda)
    project = projects.create_team(db, owner, name="Shared", color="#f0b46a", description="")
    one = workflows.create(db, owner, name="Shared one", project_id=project.id)
    workflows.create(db, owner, name="Shared two", project_id=project.id)
    return project.id, one.id, wanda.id


def _signed_in_as_wanda() -> httpx.Client:
    client = httpx.Client(base_url=base, follow_redirects=False, timeout=10)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    client.post("/login", data={"email": "wanda@example.com", "password": PASSWORD, "csrf_token": token},
                headers={"Origin": base})
    return client


def permissions_on_workflows(b):
    """Design of roles and workflow permissions (W3-W5) in the browser: the owner gives one
    workflow of a project to Wanda in its Permissions, the page comes back with the dialog open and
    her in it; Wanda then sees that workflow alone, its project as a name; the pills say off."""
    project_id, flow_id, wanda_id = _in_the_database(_a_workflow_for_wanda)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow_id}")
    press(b, ".page-actions [data-dialog='permissions']")
    modal(b, "permissions")
    submitted(b, "#permissions a[data-choices]")
    modal(b, "permissions")
    choose(b, "field-member", f"user-{wanda_id}")
    choose(b, "field-new-role", "runner")
    press(b, "#permissions form.member-add button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    listed = b.js("[...document.querySelectorAll('#permissions-workflow .member-name')].map(e => e.textContent.trim())")
    check(listed == ["Wanda"] and b.js("document.getElementById('permissions').open"),
          "a workflow given to a person in Permissions comes back with the dialog open and her in it",
          json.dumps(listed, ensure_ascii=False))
    check("· " in (b.js("(document.querySelector('.workflow-where .env-pill') || {}).textContent || ''") or "")
          and bool(b.js("!!document.querySelector('.workflow-where .env-pill.env-off')")),
          "the pill of a UAT that is off says so", "")
    theme = b.js("document.documentElement.dataset.theme")
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        b.goto(base + f"/workflows/{flow_id}")
        look_dialog(b, ".page-actions [data-dialog='permissions']", "permissions",
                    "the dialog Permissions of a workflow", "workflow-permissions", theme, width)
        b.goto(base + f"/projects/{project_id}")
        look(b, "a project's page with Permissions", "project-permissions", theme, width)
    b.viewport(WIDE, HEIGHT)
    wanda = _signed_in_as_wanda()
    try:
        overview = wanda.get("/").text
        names = re.findall(r'class="workflow-name" href="/workflows/\d+">([^<]+)<', overview)
        project_page = wanda.get(f"/projects/{project_id}").status_code
        flow_page = wanda.get(f"/workflows/{flow_id}").text
    finally:
        wanda.close()
    check(names == ["Shared one"] and project_page == 404 and f'href="/projects/{project_id}"' not in overview
          and f'href="/projects/{project_id}"' not in flow_page and "Shared" in flow_page,
          "somebody given one workflow sees it alone, its project as a name",
          json.dumps([names, project_page], ensure_ascii=False))
    errors.fresh(b)


def _a_flow_for_the_editor(db):
    from sqlalchemy import select

    from flowyard import workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    return workflows.create(db, owner, name="Editor flow").id


def _saved_meanwhile(db, flow_id, base):
    """Another save of the workflow while the editor is open (design of the editor, E6)."""
    from sqlalchemy import select

    from flowyard import workflow_versions
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    theirs = {"engine_version": 1, "settings": {}, "edges": [], "nodes": [
        {"id": "their-step", "name": "Their request", "type": "httpRequest", "type_version": 1, "position": [0, 300],
         "params": {"method": "GET", "url": "https://theirs.example"}, "credentials": {}, "settings": {}}]}
    return workflow_versions.save(db, owner, flow_id, target="uat", base_version=base, definition=theirs).number


STEPS = "document.querySelectorAll('.editor-canvas .vue-flow__node').length"
# In brackets: "x || ''.includes(...)" would be any text at all (it hid two waits of the editor's steps).
STATUS = "((document.querySelector('.editor-status') || {}).textContent || '')"


def in_view_click(b, selector):
    """A click on an element of the step's settings window, brought into view first: the window of
    HTTP Request is taller than the screen, and a click where a field is out of view lands outside."""
    b.js(f"document.querySelector({json.dumps(selector)}).scrollIntoView({{block: 'center'}})")
    b.click(selector)


def window_text(b):
    """A click on the text of the step's settings window, brought into view first: the window scrolls
    to a field further down, and a click on the text's old place would land outside the window."""
    b.js("document.querySelector('.settings-window .settings-data .settings-note').scrollIntoView({block: 'center'})")
    b.click(".settings-window .settings-data .settings-note")


def the_editor(b):
    """Design of the editor (E1-E6) in the browser: the workflow's page shows the flow and opens the
    editor; a click on the empty canvas opens Steps, a click on a step adds it at that point and
    opens its settings, a step dragged from Steps lands where it is let go; steps connect; Backspace
    in a field edits it and keeps the step, and on the window's text does nothing; a number the
    browser cannot read says so; Save to UAT stores version 2; a save that meets a newer version
    shows your changes since your version and theirs, the bar its versions, and Merge puts only your
    changes beside it, marked, with the panel kept; Delete outside a field removes the selected step;
    leaving after a save does not ask, leaving with a change or a field typed into asks."""
    theme = b.js("document.documentElement.dataset.theme")
    flow = _in_the_database(_a_flow_for_the_editor)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}")
    loaded(b, "!!document.querySelector('.editor-preview')")
    press(b, f"a[href='/workflows/{flow}/editor']")
    # the editor's page, not the preview of the workflow's page (the same canvas)
    loaded(b, "location.pathname.endsWith('/editor') && !!document.querySelector('.editor-canvas .vue-flow__pane')")
    left, top, width, height = b.js(PANE)
    spot = (left + width * 0.25, top + height * 0.3)  # away from the middle (review of plan 10, I3)
    b.click_at(*spot)
    loaded(b, "!!document.querySelector('.store')")
    look(b, "the editor with Steps open", "editor-steps", theme, WIDE)
    # the owner, 4. 12.: the × stays at hand at the bottom of the list, and another click on the empty canvas
    # closes Steps (a third opens it again)
    # every section opened (plan 69: it opens folded), so the list is long
    b.js("[...document.querySelectorAll('.store [data-store-toggle]')].forEach(e => e.click())")
    reach = b.js("""(() => {
      const store = document.querySelector('.store'); store.scrollTop = store.scrollHeight;
      const box = store.getBoundingClientRect(), close = store.querySelector('.store-head button').getBoundingClientRect();
      return {scrolled: store.scrollTop > 0, closeShown: close.top >= box.top && close.bottom <= box.bottom};
    })()""")
    b.click_at(*spot)
    loaded(b, "!document.querySelector('.store')")
    b.click_at(*spot)
    loaded(b, "!!document.querySelector('.store')")
    check(all(reach.values()), "Steps keeps its × in sight at the bottom of the list, and another click on the empty"
          " canvas closes it", json.dumps(reach))
    pane = b.centre(".editor-canvas .vue-flow__pane")
    # Plan 69 (the owner, 8. 12.): the store opens folded; a search opens what matches; clearing it folds them again;
    # Enter on a heading opens it
    toggles = "[...document.querySelectorAll('.store [data-store-toggle]')]"
    seen = "[...document.querySelectorAll('.store [data-step-type]')].filter(e => e.offsetParent).map(e => e.dataset.stepType)"
    folded = b.js(f"{toggles}.every(e => e.getAttribute('aria-expanded') === 'false') && {seen}.length === 0")
    sections = b.js("[...document.querySelectorAll('.store [data-store-section]')].map(e => e.dataset.storeSection)")
    look(b, "Steps folded: Flowyard, then the services with their tiles (plan 72)", "store-folded", theme, WIDE)
    typed = ("(text) => { const e = document.querySelector('.store-search'); e.value = text; "
             "e.dispatchEvent(new Event('input', {bubbles: true})); }")
    b.js(f"({typed})('disc')")
    loaded(b, f"{seen}.length > 0")
    searched = b.js(seen)
    # review of plans 69-73: a heading folds its section during a search too; a trigger's hidden word apart from its name
    trigger_word = b.js("document.querySelector('.store [data-step-type=discordTrigger] .sr-only')?.textContent || ''")
    b.js("document.querySelector('.store [data-store-section=discord] [data-store-toggle]').click()")
    loaded(b, "!document.querySelector('.store [data-step-type=discordSend]').offsetParent")  # Notify names it too
    folded_in_search = b.js("document.querySelector('.store [data-store-section=discord] [data-store-toggle]')"
                            ".getAttribute('aria-expanded') === 'false'")
    b.js(f"({typed})('')")
    loaded(b, f"{seen}.length === 0")
    b.js(f"{toggles}[0].focus()")
    b.key(" ", "Space", 32)
    loaded(b, f"{toggles}[0].getAttribute('aria-expanded') === 'true'")
    opened = b.js(seen)
    # Plan 72 (the owner, 8. 12.): Flowyard's own steps in one section under the headings of their groups, "Services"
    # before the services, each section with its tile
    built_in = b.js("[...document.querySelectorAll('.store [data-store-part]')].map(e => e.dataset.storePart)")
    caption = b.js("(() => { const c = document.querySelector('.store .store-caption'); return !!c && "
                   "c.nextElementSibling?.dataset.storeSection; })()")
    tiles = b.js("[...document.querySelectorAll('.store [data-store-section]')].every(s => "
                 "s.querySelector('[data-store-toggle] .section-tile svg'))")
    check(folded and sections[0] == "flowyard" and "discord" in sections
          and built_in == ["trigger", "action", "logic", "data"] and caption == sections[1] and tiles
          and {"discordSend", "discordTrigger"} <= set(searched) and len(searched) <= 4  # Notify names Discord too
          and opened and "discordTrigger" not in opened and folded_in_search and trigger_word.startswith(", "),
          "the store opens folded: Flowyard's steps under the headings of their groups, then the services, each with "
          "its tile; a search opens only what matches and clearing it folds them again; Space on a heading opens it "
          "(plans 69, 72; a heading folds during a search too)",
          json.dumps([folded, sections, built_in, caption, tiles, searched, opened, folded_in_search, trigger_word]))
    _both_themes_and_a_phone(b, "store-sections")
    b.js(f"{toggles}[0].click()")
    press(b, store_step(b, "manualTrigger"))
    loaded(b, f"{STEPS} === 1 && !!document.querySelector('.settings-window')")
    first = b.js("(function () { const r = document.querySelector('.editor-canvas .vue-flow__node').getBoundingClientRect();"
                 " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    check(abs(first[0] - spot[0]) < 30 and abs(first[1] - spot[1]) < 30,
          "a click on a step of Steps adds it where the canvas was clicked, and opens its settings",
          json.dumps([first, spot]))
    b.key("Escape", "Escape", 27)
    press(b, "[data-add-step]")
    loaded(b, "!!document.querySelector('.store')")
    # in view first: the list grew (plan 36's starts) and HTTP Request may be below the window's edge
    http_step = store_step(b, "httpRequest")
    b.js(f"document.querySelector({json.dumps(http_step)}).scrollIntoView({{block: 'center'}})")
    dropped = b.drag_and_drop(b.centre(http_step), (pane[0] + 260, pane[1] + 120))
    loaded(b, f"{STEPS} === 2")
    landed = b.js("(function () { const n = [...document.querySelectorAll('.editor-canvas .vue-flow__node')].pop()"
                  ".getBoundingClientRect(); return [n.left + n.width / 2, n.top + n.height / 2]; })()")
    check(dropped and abs(landed[0] - pane[0] - 260) < 30 and abs(landed[1] - pane[1] - 120) < 30,
          "a step dragged from Steps lands where it is let go", json.dumps([dropped, landed]))
    look(b, "the settings window of a step", "editor-settings", theme, WIDE)
    in_view_click(b, "#param-url")
    b.type_text("https://example.com/orders!")
    b.key("Backspace", "Backspace", 8)
    kept = b.js(STEPS)
    window_text(b)  # the focus leaves the field for the window
    b.key("Delete", "Delete", 46)
    b.key("Backspace", "Backspace", 8)
    on_the_window = b.js(STEPS)
    in_view_click(b, "#param-timeout_seconds")
    b.key("End", "End", 35)
    b.type_text("e")
    window_text(b)
    loaded(b, "!!document.querySelector('[data-param=timeout_seconds] .settings-problem')")
    number = b.js("document.querySelector('[data-param=timeout_seconds] .settings-problem').textContent")
    in_view_click(b, "#param-timeout_seconds")
    b.key("End", "End", 35)
    b.key("Backspace", "Backspace", 8)
    window_text(b)
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    b.drag(b.centre(".editor-canvas .vue-flow__node:nth-of-type(1) .step-out-dot"),
           b.centre(".editor-canvas .vue-flow__node:nth-of-type(2) .step-in"))
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__edge').length === 1")
    # A connection let go on the empty canvas opens Steps there, and the step chosen comes connected to it
    # (the owner, 30. 11.: it came unconnected); one undo takes the step and its connection.
    out = b.centre(".editor-canvas .vue-flow__node:nth-of-type(2) .step-out-dot")
    b.drag(out, (out[0] + 150, out[1] + 130))
    loaded(b, "!!document.querySelector('.store')")
    press(b, store_step(b, "httpRequest"))
    loaded(b, f"{STEPS} === 3 && !!document.querySelector('.settings-window')")
    # the connection is drawn a moment after the step (it failed once with [1, 1] on a slow run, 3. 12.)
    until(b, "document.querySelectorAll('.editor-canvas .vue-flow__edge').length === 2", timeout=3)
    joined = [b.js("document.querySelectorAll('.editor-canvas .vue-flow__edge').length")]
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    b.key("z", "KeyZ", 90, modifiers=2)
    loaded(b, f"{STEPS} === 2")
    joined.append(b.js("document.querySelectorAll('.editor-canvas .vue-flow__edge').length"))
    check(joined == [2, 1], "a connection let go on the canvas: the step chosen in Steps comes connected, one undo takes both",
          json.dumps(joined))
    check(kept == 2, "Backspace in a field of the settings edits the field and keeps the step", str(kept))
    check(on_the_window == 2, "Delete and Backspace on the settings window's text keep the step (review of plan 09, I1)",
          str(on_the_window))
    check(number == "Tohle není číslo.", "a number the browser cannot read says so (review of plan 09, M4)", number)
    menu = []
    press(b, "[data-save-menu]")
    loaded(b, "!!document.querySelector('.save-menu-list')")
    menu.append(b.js("[[...document.querySelectorAll('.save-menu-list [data-save]')].map(x => x.dataset.save).join(),"
                     " document.activeElement?.dataset.save || '']"))
    moved = []  # the arrows and End move along it (review of plan 17, minor 3)
    for key, code in (("ArrowDown", 40), ("ArrowDown", 40), ("End", 35)):
        b.key(key, key, code)
        moved.append(b.js("document.activeElement?.dataset.save || ''"))
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.save-menu-list')")
    menu.append(b.js("[document.activeElement?.hasAttribute('data-save-menu'), document.querySelectorAll('.editor-canvas .vue-flow__node').length]"))
    press(b, "[data-save-menu]")
    loaded(b, "!!document.querySelector('.save-menu-list')")
    b.click(".editor-status")
    menu.append(b.js("!document.querySelector('.save-menu-list')"))
    check(moved == ["production", "uat", "production"], "the arrows and End move along the Save menu (minor 3)",
          json.dumps(moved))
    check(menu[0] == ["uat,production", "uat"] and menu[1] == [True, 2] and menu[2] is True,
          "one Save drops down to UAT and production; Escape closes it back to Save and keeps the steps,"
          " a click outside closes it (plan 17, Task 1)", json.dumps(menu))
    corners = b.js("""(() => {
      const box = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
      const pane = box('.editor-body');
      const top = ['[data-undo]', '[data-redo]', '[data-zoom-in]', '[data-zoom-out]'].map(box);
      const bottom = ['[data-tidy]', '[data-fit]'].map(box);
      const bar = document.querySelector('.editor-tools');
      return {stacked: top.every((b, i) => i === 0 || (b[0] === top[0][0] && b[1] > top[i - 1][3])),
              topRight: pane[2] - top[0][2] < 24 && top[0][1] - pane[1] < 24,
              sideBySide: bottom[1][1] === bottom[0][1] && bottom[1][0] > bottom[0][2],
              bottomLeft: bottom[0][0] - pane[0] < 24 && pane[3] - bottom[0][3] < 24,
              barFree: !bar.querySelector('[data-undo], [data-redo], [data-zoom-in], [data-zoom-out], [data-tidy], [data-fit], [data-save]')};
    })()""")
    check(all(corners.values()), "Undo, Redo, Zoom in and out stacked at the canvas's top right, Tidy up and Fit to view side"
          " by side at its bottom left, none of them in the bar (plan 17, Task 2)", json.dumps(corners))
    save_to(b, "uat")
    loaded(b, f"{STATUS}.includes('2')")
    back = until(b, "document.activeElement?.hasAttribute('data-save-menu')", timeout=3)
    check(back, "after a save from the menu the focus is back on Save (review of plan 17, minor 3)")
    pills = b.js("[...document.querySelectorAll('.editor-bar .env-pill')].map(p => p.textContent.trim())")
    check(pills[0].startswith("UAT v2"), "Save to UAT stores version 2 and the bar says so",
          json.dumps([pills, b.js(STATUS)], ensure_ascii=False))
    for width in (WIDE, PHONE):
        b.viewport(width, HEIGHT)
        look(b, "the editor with two connected steps", "editor", theme, width)
    b.viewport(WIDE, HEIGHT)
    # A click on a step shows the bar over it, not its window; the hand points; Escape hides the bar (plan 19).
    b.click(".editor-canvas .vue-flow__node:nth-of-type(2)")
    loaded(b, "!!document.querySelector('[data-step-edit]')")
    bar = b.js("[!!document.querySelector('.settings-window'),"
               " getComputedStyle(document.querySelector('.editor-canvas .vue-flow__node')).cursor]")
    b.key("Escape", "Escape", 27)
    gone = until(b, "!document.querySelector('[data-step-edit]')", timeout=3)
    check(bar == [False, "pointer"] and gone, "a click on a step shows the bar over it instead of its window, the hand "
          "points over a step, and Escape hides the bar (plan 19)", json.dumps([bar, gone]))
    # On a phone the bar stays inside the canvas, its buttons whole (the reviewer of plan 19 asked).
    b.viewport(PHONE, HEIGHT)
    time.sleep(0.5)  # the canvas takes the phone's width first
    press(b, "[data-fit]")  # both steps in the phone's view
    time.sleep(0.5)
    b.click(".editor-canvas .vue-flow__node:nth-of-type(2)")
    loaded(b, "!!document.querySelector('[data-step-edit]')")
    placed = ("(() => { const bar = document.querySelector('.step-toolbar').getBoundingClientRect();"
              " const canvas = document.querySelector('.editor-canvas').getBoundingClientRect();"
              " return [bar.top >= canvas.top - 1, bar.left >= canvas.left - 1, bar.right <= canvas.right + 1]; })()")
    until(b, f"{placed}.every(Boolean)", timeout=3)  # the bar moves in once it is drawn
    inside = b.js(placed)
    look(b, "the bar over a clicked step", "editor-step-bar", theme, PHONE)
    b.key("Escape", "Escape", 27)
    until(b, "!document.querySelector('[data-step-edit]')", timeout=3)
    b.viewport(WIDE, HEIGHT)
    check(inside == [True, True, True], "on a phone the bar over a step stays inside the canvas (plan 19)", json.dumps(inside))
    # a change, then a save that meets a newer version: Changes, then Merge, then a save
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(2)")
    loaded(b, "!!document.querySelector('#param-url')")
    in_view_click(b, "#param-url")
    b.type_text("/v2")
    b.key("Escape", "Escape", 27)
    _in_the_database(lambda db: _saved_meanwhile(db, flow, 2))
    save_to(b, "uat")
    loaded(b, "!!document.querySelector('.changes') && [...document.querySelectorAll('.editor-bar .env-pill')]"
              ".some(p => p.textContent.includes('v3'))")
    look(b, "Changes after a save that met a newer version", "editor-changes", theme, WIDE)
    panel = b.js("({title: document.querySelector('.changes .store-hint').textContent.trim(),"
                 " sections: [...document.querySelectorAll('.changes .changes-title')].map(e => e.textContent.trim()),"
                 " details: [...document.querySelectorAll('.changes .changes-detail')].map(e => e.textContent.trim())})")
    check(re.search(r"verzi 3 \(.*\d{1,2}:\d{2}", panel["title"]) is not None
          and panel["sections"] == ["Tvoje změny od verze 2", "Ve verzi 3"]
          and any(detail.startswith("URL: https://example.com/orders →") for detail in panel["details"]),
          "Changes after a conflict: when the other save was, your changes since your version and theirs, settings"
          " by their labels; the bar shows version 3 (review of plan 09, I4, M2, M3, M5)",
          json.dumps(panel, ensure_ascii=False))
    press(b, "[data-merge]")
    loaded(b, "!document.querySelector('[data-merge]')")
    names = b.js("[...document.querySelectorAll('.editor-canvas .step-name')].map(e => e.textContent.trim())")
    marks = b.js("[...document.querySelectorAll('.editor-canvas .step-badge')].map(e => e.textContent.trim())")
    kept_panel = b.js("!!document.querySelector('.changes')")
    check(sorted(names) == ["HTTP Request", "Their request"] and marks == ["Tvoje změna"] and kept_panel,
          "Merge puts only your changes beside the newer version, marked, and keeps Changes open"
          " (the walk-through reads Czech; review of plan 09, I4, M3)", json.dumps([names, marks, kept_panel],
                                                                                    ensure_ascii=False))
    b.click(".changes [aria-label='Zavřít']")
    save_to(b, "uat")
    loaded(b, f"{STATUS}.includes('4')")
    asked = len(b.dialogs)
    b.goto(base + f"/workflows/{flow}")
    check(len(b.dialogs) == asked, "leaving the editor right after a save does not ask (review of plan 09, M12)",
          json.dumps(b.dialogs))
    # Delete outside a field removes the selected step
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('.settings-window')")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    b.key("Delete", "Delete", 46)
    loaded(b, f"{STEPS} === 1")
    check(b.js(STEPS) == 1, "Delete on the canvas removes the selected step (review of plan 09, M12)", str(b.js(STEPS)))
    # leaving with a change asks nothing: it is kept as a draft and comes back (the owner, 7. 12.); Discard drops it
    DRAFT_BACK = "!!document.querySelector('[data-draft-discard]')"
    asked = len(b.dialogs)
    b.goto(base + f"/workflows/{flow}")
    check(len(b.dialogs) == asked, "leaving the editor with a change asks nothing: it is kept as a draft (7. 12.)",
          json.dumps(b.dialogs))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 1 && {DRAFT_BACK}")
    check(b.js(STEPS) == 1 and b.js(DRAFT_BACK), "the change comes back when the editor opens again (draft, 7. 12.)",
          str(b.js(STEPS)))
    b.click("[data-draft-discard]")
    loaded(b, f"{STEPS} === 2 && !{DRAFT_BACK}")
    check(b.js(STEPS) == 2, "Discard them shows what is saved (draft, 7. 12.)", str(b.js(STEPS)))
    # ... and so does a field typed into but not left yet (review of plan 09, I2: its change is made as one leaves)
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('#param-url')")
    in_view_click(b, "#param-url")
    b.type_text("/typed")
    loaded(b, "document.querySelector('#param-url').value.endsWith('/typed')")  # typed before leaving (a busy machine)
    asked = len(b.dialogs)
    b.goto(base + f"/workflows/{flow}")
    check(len(b.dialogs) == asked, "leaving with a field typed into but not left asks nothing either", json.dumps(b.dialogs))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, DRAFT_BACK)
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('#param-url')")
    check(b.js("document.querySelector('#param-url').value.endsWith('/typed')"),
          "a field typed into but not left comes back in the draft (review of plan 09, I2; 7. 12.)",
          str(b.js("document.querySelector('#param-url').value")))
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    b.click("[data-draft-discard]")
    loaded(b, f"{STEPS} === 2 && !{DRAFT_BACK}")
    the_canvas_moves(b, flow)
    sticky_notes(b, flow)
    errors.fresh(b)


VIEW = "document.querySelector('.editor-canvas .vue-flow__viewport').style.transform"
PANE = ("(r => [r.left, r.top, r.width, r.height])"
        "(document.querySelector('.editor-canvas .vue-flow__pane').getBoundingClientRect())")
IN_VIEW = ("(p => [...document.querySelectorAll('.editor-canvas .vue-flow__node')].every(n => { const r = n.getBoundingClientRect();"
           " return r.left >= p.left && r.right <= p.right && r.top >= p.top && r.bottom <= p.bottom; }))"
           "(document.querySelector('.editor-canvas .vue-flow__pane').getBoundingClientRect())")


def _scale(view: str) -> float:
    return float(re.search(r"scale\(([\d.]+)\)", view).group(1))


def the_preview_stays_still(b, flow):
    """The workflow's page: over the preview the wheel scrolls the page and the preview stays as it
    is, and Space is the page's (review of plan 10, I1: the library's defaults took both)."""
    b.viewport(WIDE, 520)  # a page that scrolls
    try:
        b.goto(base + f"/workflows/{flow}")
        loaded(b, "!!document.querySelector('.editor-preview .vue-flow__viewport')")
        b.js("document.querySelector('.editor-preview').scrollIntoView({block: 'end'})")
        preview = ".editor-preview .vue-flow__viewport"
        # the preview fits the flow into view once it is drawn: measure after it has (a slow machine, plan 50's PG run)
        settled = None
        for _ in range(20):
            now = b.js(f"document.querySelector('{preview}').style.transform")
            if now == settled:
                break
            settled = now
            time.sleep(0.25)
        before = b.js(f"[scrollY, document.querySelector('{preview}').style.transform]")
        middle = b.centre(".editor-preview")
        b.wheel(*middle, -200)
        time.sleep(0.4)
        after = b.js(f"[scrollY, document.querySelector('{preview}').style.transform]")
        space = b.js("(() => { const e = new KeyboardEvent('keydown', {key: ' ', code: 'Space', bubbles: true,"
                     " cancelable: true}); document.body.dispatchEvent(e); return e.defaultPrevented; })()")
    finally:
        b.viewport(WIDE, HEIGHT)
    check(after[0] < before[0] and after[1] == before[1] and not space,
          "over the workflow's preview the wheel scrolls the page and Space stays the page's (review of plan 10, I1)",
          json.dumps([before, after, space]))


def _settled(b, expression, *, quiet=0.4, timeout=5.0):
    """The value of `expression` once it stays the same for `quiet` seconds."""
    seen, since, ends = b.js(expression), time.monotonic(), time.monotonic() + timeout
    while time.monotonic() < ends:
        time.sleep(0.1)
        now = b.js(expression)
        if now != seen:
            seen, since = now, time.monotonic()
        elif time.monotonic() - since >= quiet:
            break
    return seen


NOTES = "document.querySelectorAll('.editor-canvas .vue-flow__node-note').length"
ONLY_STEPS = "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length"


def _rect(b, selector):
    return b.js(f"(r => [r.left, r.top, r.right, r.bottom])(document.querySelector({json.dumps(selector)})"
                ".getBoundingClientRect())")


def _right_click(b, x, y):
    b.mouse("mouseMoved", x, y)
    b.mouse("mousePressed", x, y, buttons=2, button="right")
    b.mouse("mouseReleased", x, y, buttons=0, button="right")


def sticky_notes(b, flow):
    """Plan 62 (the owner, 8. 12.): the right button opens the editor's menu, Add a sticky note sticks one to a step's
    side or puts it free on the canvas, a free one is dragged, a stuck one follows its step, Edit and Remove; a drag
    of the right button no longer moves the canvas; on a phone a long press opens the menu."""
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{ONLY_STEPS} === 2 && {NOTES} === 0")
    view = _settled(b, VIEW)
    left, top, width, height = b.js(PANE)
    b.mouse("mouseMoved", left + 40, top + height - 120)
    b.mouse("mousePressed", left + 40, top + height - 120, buttons=2, button="right")
    for i in range(1, 7):
        b.mouse("mouseMoved", left + 40 + 20 * i, top + height - 120, buttons=2)
    b.mouse("mouseReleased", left + 160, top + height - 120, buttons=0, button="right")
    still = b.js(VIEW) == view
    b.key("Escape", "Escape", 27)
    step = _rect(b, ".editor-canvas .vue-flow__node-step:nth-of-type(2)")
    _right_click(b, (step[0] + step[2]) / 2, (step[1] + step[3]) / 2)
    loaded(b, "!!document.querySelector('[data-editor-menu]')")
    items = b.js("[...document.querySelectorAll('[data-menu-action]')].map((one) => one.dataset.menuAction).join(',')")
    press(b, "[data-menu-action=add-note]")
    loaded(b, "!!document.querySelector('[data-note-window]')")
    preselected = b.js("document.querySelector('[data-note-step]')?.value || ''")
    b.type_text("Token je Pavlův")
    b.click("[data-note-side=right]")
    b.click("[data-note-save]")
    loaded(b, f"{NOTES} === 1")
    note = _rect(b, ".editor-canvas .vue-flow__node-note")
    check(still and items == "add-note,pack" and preselected and note[0] >= step[2],
          "a right click on a step opens the editor's menu, Add a sticky note sticks one to the step's right side; a "
          "drag of the right button does not move the canvas (plan 62)", json.dumps([still, items, preselected, note, step]))
    # free on the canvas, where the menu opened, dragged by the mouse
    _right_click(b, left + 60, top + height - 140)
    press(b, "[data-menu-action=add-note]")
    loaded(b, "document.querySelector('[data-note-where=free]')?.checked")
    b.type_text("Volná poznámka")
    b.click("[data-note-save]")
    loaded(b, f"{NOTES} === 2")
    free_js = ("(r => [r.left + 20, r.top + 12])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
               ".find((one) => one.textContent.includes('Volná')).getBoundingClientRect())")
    free = b.js(free_js)
    b.drag(free, (free[0] + 90, free[1] - 40))
    until(b, f"{free_js}[0] > {free[0] + 40}", timeout=3)
    moved = b.js(free_js)
    # the stuck one follows its step when the step is moved
    b.drag(((step[0] + step[2]) / 2, (step[1] + step[3]) / 2), ((step[0] + step[2]) / 2 + 60, (step[1] + step[3]) / 2 + 80))
    until(b, "(r => r.left)(document.querySelector('.editor-canvas .vue-flow__node-step:nth-of-type(2)')"
             f".getBoundingClientRect()) > {step[0] + 30}", timeout=3)
    after = _rect(b, ".editor-canvas .vue-flow__node-step:nth-of-type(2)")
    stuck = b.js("(r => [r.left, r.top])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
                 ".find((one) => one.textContent.includes('Token')).getBoundingClientRect())")
    check(moved[0] - free[0] > 40 and abs(stuck[1] - after[1]) < 2 and stuck[0] >= after[2],
          "a free note is dragged, a stuck one follows its step (plan 62)", json.dumps([free, moved, after, stuck]))
    # the owner, 8. 12.: the stuck note jumped once the step was let go; it moves with it while it is dragged
    held = _rect(b, ".editor-canvas .vue-flow__node-step:nth-of-type(2)")
    grip = ((held[0] + held[2]) / 2, (held[1] + held[3]) / 2)
    b.mouse("mouseMoved", *grip)
    b.mouse("mousePressed", *grip, buttons=1)
    for i in range(1, 9):
        b.mouse("mouseMoved", grip[0] + 8 * i, grip[1] + 5 * i, buttons=1)
    stuck_js = ("(r => [r.left, r.top])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
                ".find((one) => one.textContent.includes('Token')).getBoundingClientRect())")
    step_js = ("(r => [r.left, r.top, r.right])(document.querySelector('.editor-canvas .vue-flow__node-step:"
               "nth-of-type(2)').getBoundingClientRect())")
    until(b, f"{step_js}[0] > {held[0] + 40} && Math.abs({stuck_js}[1] - {step_js}[1]) < 2", timeout=2)
    during = [b.js(step_js), b.js(stuck_js)]
    b.mouse("mouseReleased", grip[0] + 64, grip[1] + 40, buttons=0)
    check(during[0][0] > held[0] + 40 and abs(during[1][1] - during[0][1]) < 2 and during[1][0] >= during[0][2],
          "a stuck note moves with its step while the step is dragged, not only once it is let go (the owner, 8. 12.)",
          json.dumps(during))
    # review of plan 62: a double click on a note opens no step's window; Delete with the menu open removes no step
    note_js = ("(r => [r.left + 20, r.top + 12])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
               ".find((one) => one.textContent.includes('Token')).getBoundingClientRect())")
    b.js("[...document.querySelectorAll('.editor-canvas .vue-flow__node-note')].find((one) => one.textContent"
         ".includes('Token')).dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))")
    time.sleep(0.4)
    no_window = not b.js("!!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas .vue-flow__node-step:nth-of-type(2)")
    loaded(b, "!!document.querySelector('.settings-window')")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    spot = b.js(note_js)
    _right_click(b, *spot)
    loaded(b, "!!document.querySelector('[data-editor-menu]')")
    b.key("Delete", "Delete", 46)
    time.sleep(0.3)
    kept = b.js(ONLY_STEPS) == 2
    b.key("Escape", "Escape", 27)
    # a long note on the top grows upward, over nothing; made free it stays where it was drawn
    _right_click(b, *b.js(note_js))
    press(b, "[data-menu-action=edit-note]")
    loaded(b, "!!document.querySelector('[data-note-window]')")
    fill(b, "[data-note-text]", "Token\n" + "\n".join(f"line {n}" for n in range(9)))
    b.js("document.querySelector('[data-note-text]').dispatchEvent(new Event('input'))")
    b.click("[data-note-side=top]")
    b.click("[data-note-save]")
    until(b, "!document.querySelector('[data-note-window]')", timeout=3)
    time.sleep(0.8)
    overlap = b.js("""(() => { const s = document.querySelector('.editor-canvas .vue-flow__node-step:nth-of-type(2)')
        .getBoundingClientRect(); return [...document.querySelectorAll('.editor-canvas .vue-flow__node-note')].some((n) => {
        const r = n.getBoundingClientRect(); return r.left < s.right && s.left < r.right && r.top < s.bottom
        && s.top < r.bottom; }); })()""")
    drawn = b.js("(r => [r.left, r.top])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
                 ".find((one) => one.textContent.includes('Token')).getBoundingClientRect())")
    _right_click(b, drawn[0] + 30, drawn[1] + 30)
    press(b, "[data-menu-action=edit-note]")
    loaded(b, "!!document.querySelector('[data-note-window]')")
    b.click("[data-note-where=free]")
    b.click("[data-note-save]")
    until(b, "!document.querySelector('[data-note-window]')", timeout=3)
    time.sleep(0.6)
    freed = b.js("(r => [r.left, r.top])([...document.querySelectorAll('.editor-canvas .vue-flow__node-note')]"
                 ".find((one) => one.textContent.includes('Token')).getBoundingClientRect())")
    # the menu by the window's corner stays inside it
    _right_click(b, left + width - 6, top + height - 6)
    loaded(b, "!!document.querySelector('[data-editor-menu]')")
    inside = b.js("(r => r.right <= innerWidth && r.bottom <= innerHeight)(document.querySelector('[data-editor-menu]')"
                  ".getBoundingClientRect())")
    b.key("Escape", "Escape", 27)
    check(no_window and kept and not overlap and abs(freed[0] - drawn[0]) < 3 and abs(freed[1] - drawn[1]) < 3
          and inside, "a note: a double click opens no step, Delete in its menu removes no step, a long one on the "
          "top covers no step, made free it stays where it was, the menu stays in the window (review of plan 62)",
          json.dumps([no_window, kept, overlap, drawn, freed, inside]))
    # Edit and Remove from the menu on a note; the step's move is dropped with the draft afterwards
    _right_click(b, *b.js(note_js))
    loaded(b, "!!document.querySelector('[data-menu-action=edit-note]')")
    press(b, "[data-menu-action=edit-note]")
    loaded(b, "document.querySelector('[data-note-text]')?.value.startsWith('Token')")
    press(b, "[data-note-remove]")
    loaded(b, f"{NOTES} === 1")
    gone = b.js(f"{NOTES} === 1 && !document.querySelector('[data-note-window]')")
    _right_click(b, *b.js(free_js))
    press(b, "[data-menu-action=remove-note]")
    loaded(b, f"{NOTES} === 0")
    check(gone and b.js(f"{NOTES}") == 0, "Edit the note shows its text; Remove the note, from its window or the menu, "
          "removes it alone (plan 62)", str(b.js(NOTES)))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{ONLY_STEPS} === 2")
    if b.js("!!document.querySelector('[data-draft-discard]')"):
        b.click("[data-draft-discard]")
        loaded(b, "!document.querySelector('[data-draft-discard]')")
    # a phone: a long press opens the menu (no right button there)
    b.phone(390, 844)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{ONLY_STEPS} === 2")
    spot = _rect(b, ".editor-canvas .vue-flow__node-step")
    finger = [{"x": (spot[0] + spot[2]) / 2, "y": (spot[1] + spot[3]) / 2, "id": 0}]
    b.command("Input.dispatchTouchEvent", type="touchStart", touchPoints=finger)
    time.sleep(0.8)
    b.command("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    opened = until(b, "!!document.querySelector('[data-editor-menu]')", timeout=3)
    b.desktop(WIDE, HEIGHT)
    check(opened, "on a phone a long press on a step opens the editor's menu (plan 62)")


def the_canvas_moves(b, flow):
    """The editor opens with every step in view; the empty canvas pans by a drag of the mouse or of
    one finger and zooms by the wheel or a pinch, and a drag opens no Steps (found on a phone,
    27. 11.: VueFlowProvider turned the library's pan and zoom off, and fit-view-on-init is fit-view
    in @xyflow/vue 2)."""
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    check(b.js(IN_VIEW), "the editor opens with every step in view", b.js(VIEW))
    left, top, width, height = b.js(PANE)
    corner = (left + 30, top + height - 80)  # beside the fitted steps, above Tidy up and Fit to view (plan 17)
    before = _settled(b, VIEW)  # the first fit done (on a slower start it came after the first read)
    b.mouse("mouseMoved", *corner)
    b.mouse("mousePressed", *corner, buttons=4, button="middle")
    # a hand that holds it: the cursor of what is under the pointer, the pane's ::before where the library puts it
    grabbing = b.js("(() => { const e = document.elementFromPoint(%f, %f);"
                    " return e.classList.contains('vue-flow__pane') ? getComputedStyle(e, '::before').cursor"
                    " : getComputedStyle(e).cursor; })()" % corner)
    b.mouse("mouseReleased", *corner, buttons=0, button="middle")
    b.middle_drag(corner, (corner[0] + 150, corner[1] - 100))
    loaded(b, f"{VIEW} !== {json.dumps(before)}")
    dragged = b.js(VIEW)
    menu_kept = b.js("!document.querySelector('.store')")
    b.wheel(*corner, -300)
    loaded(b, f"{VIEW} !== {json.dumps(dragged)}")
    wheeled = b.js(VIEW)
    check(menu_kept and grabbing == "grabbing" and _scale(dragged) == _scale(before) and _scale(wheeled) > _scale(dragged),
          "a drag of the wheel (the middle button) on the empty canvas pans it (Steps stay closed), the wheel zooms "
          "(the owner, 7. 12.; 8. 12.: the wheel, not the right button)", json.dumps([before, dragged, wheeled]))
    # the owner, 7. 12.: held in the map, the view's middle stays under the pointer inside it, and at its edge the box
    # stops in the map (a margin past the flow) instead of leaping off
    m = b.js("(() => { const r = document.querySelector('[data-minimap]').getBoundingClientRect();"
             " return [r.left, r.top, r.width, r.height]; })()")
    box_js = ("(() => { const s = document.querySelector('[data-minimap] svg'); const r = s.getBoundingClientRect();"
              " const [bx, by, bw, bh] = s.getAttribute('viewBox').split(' ').map(Number);"
              " const n = s.querySelector('path').getAttribute('d').split('z')[1].match(/-?[0-9.e]+/g).map(Number);"
              " return [r.left + (n[0] - bx) / bw * r.width, r.top + (n[1] - by) / bh * r.height,"
              " r.left + (n[0] + n[2] - bx) / bw * r.width, r.top + (n[1] + n[3] - by) / bh * r.height,"
              " r.left, r.top, r.right, r.bottom]; })()")
    start = (m[0] + m[2] / 2, m[1] + m[3] / 2)
    held_at = (m[0] + m[2] * 0.62, m[1] + m[3] * 0.6)  # inside the map
    corner = (m[0] + m[2] - 4, m[1] + 4)  # at its edge: far from the flow
    b.mouse("mouseMoved", *start)
    b.mouse("mousePressed", *start, buttons=1)
    for i in range(1, 9):
        b.mouse("mouseMoved", start[0] + (held_at[0] - start[0]) * i / 8, start[1] + (held_at[1] - start[1]) * i / 8,
                buttons=1)
        time.sleep(0.03)
    view_box = b.js(box_js)
    for i in range(1, 9):
        b.mouse("mouseMoved", held_at[0] + (corner[0] - held_at[0]) * i / 8, held_at[1] + (corner[1] - held_at[1]) * i / 8,
                buttons=1)
        time.sleep(0.03)
    edge_box = b.js(box_js)
    b.mouse("mouseReleased", *corner, buttons=0)
    middle = ((view_box[0] + view_box[2]) / 2, (view_box[1] + view_box[3]) / 2)
    under = abs(middle[0] - held_at[0]) < 3 and abs(middle[1] - held_at[1]) < 3
    inside = all(one[0] >= one[4] - 1 and one[2] <= one[6] + 1 and one[1] >= one[5] - 1 and one[3] <= one[7] + 1
                 for one in (view_box, edge_box))
    check(under and inside, "held in the map, the view's middle stays under the pointer inside it, and at its edge "
          "its box stays in the map (the owner, 7. 12.)", json.dumps([held_at, view_box, edge_box]))
    press(b, "[data-fit]") if b.js("!!document.querySelector('[data-fit]')") else None
    _settled(b, VIEW)
    # the left button draws a box on the empty canvas: the steps in it are chosen (to pack or copy them)
    boxes = b.js("[...document.querySelectorAll('.editor-canvas .vue-flow__node-step')].map((n) => {"
                 " const r = n.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })")
    from_x = min(box[0] for box in boxes) - 20
    from_y = min(box[1] for box in boxes) - 20
    to_x = max(box[2] for box in boxes) + 20
    to_y = max(box[3] for box in boxes) + 20
    placed = "[...document.querySelectorAll('.editor-canvas .vue-flow__node-step')].map((n) => n.style.transform)"
    viewed = b.js(placed)  # where the steps are on the canvas (the view may follow a box drawn to its edge)
    b.drag((from_x, from_y), (to_x, to_y))
    chosen = until(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step.selected').length === 2", timeout=5)
    check(chosen and b.js(placed) == viewed, "a drag of the left button on the empty canvas chooses the steps in its "
          "box and moves none of them (the owner, 7. 12.)", json.dumps([chosen, viewed, b.js(placed)]))
    b.click_at(from_x, to_y + 60)  # nothing chosen again
    b.key("Escape", "Escape", 27)
    step = ".editor-canvas .vue-flow__node:nth-of-type(1)"
    start = b.centre(step)
    b.drag(start, (start[0] + 30, start[1] + 30))
    loaded(b, f"(r => Math.abs(r.left + r.width / 2 - {start[0] + 30}) < 4)(document.querySelector('{step}').getBoundingClientRect())")
    moved = b.js(f"document.querySelector('{step}').style.transform")
    for _ in range(4):
        b.key("ArrowDown", "ArrowDown", 40)
    time.sleep(0.3)
    check(b.js(f"document.querySelector('{step}').style.transform") == moved,
          "the arrow keys do not move a step behind the editor's back (review of plan 10, I2)",
          json.dumps([moved, b.js(f"document.querySelector('{step}').style.transform")]))
    b.phone(412, 860)
    try:
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        until(b, "!!document.querySelector('.editor-unfinished')")  # what the check says takes a line of its own on a phone
        in_view = b.js(IN_VIEW)
        left, top, width, height = b.js(PANE)
        corner = (left + 30, top + height - 80)
        before = b.js(VIEW)
        b.touch([corner], [(corner[0] + 120, corner[1] - 150)])
        loaded(b, f"{VIEW} !== {json.dumps(before)}")
        swiped = b.js(VIEW)
        store = b.js("!!document.querySelector('.store')")
        tall = b.js("[getComputedStyle(document.body).minHeight, document.body.getBoundingClientRect().height, innerHeight]")
        # A tap on the empty canvas opens Steps with no field in focus and fields of 16 px: a phone
        # zooms the page in at a smaller field, and the canvas kept that zoom (the owner, 28. 11.).
        b.touch([corner], [corner], steps=1)
        loaded(b, "!!document.querySelector('.store')")
        tapped = b.js("[document.activeElement?.tagName || '', getComputedStyle(document.querySelector('.store-search')).fontSize,"
                      " visualViewport.scale]")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.store')")
        # + zooms the canvas; two fingers zoom the page and leave the canvas as it is (the owner, 28. 11.;
        # plan 17, Task 3)
        plus = b.centre("[data-zoom-in]")
        b.touch([plus], [plus], steps=1)
        loaded(b, f"{VIEW} !== {json.dumps(swiped)}")
        zoomed = b.js(VIEW)
        middle = (left + width / 2, top + height - 120)
        b.touch([(middle[0] - 20, middle[1]), (middle[0] + 20, middle[1])],
                [(middle[0] - 120, middle[1]), (middle[0] + 120, middle[1])])
        loaded(b, "visualViewport.scale > 1.2")
        pinched = [b.js(VIEW), b.js("visualViewport.scale")]
    finally:
        b.desktop(WIDE, HEIGHT)
    check(tapped[0] not in ("INPUT", "TEXTAREA", "SELECT") and tapped[1] == "16px" and tapped[2] == 1,
          "on a phone a tap on the canvas opens Steps with no field in focus, its fields 16 px, the page not zoomed",
          json.dumps(tapped))
    check(in_view and not store and _scale(swiped) == _scale(before) and _scale(zoomed) > _scale(swiped)
          and pinched[0] == zoomed and pinched[1] > 1.2,
          "on a phone the editor opens with its steps in view, one finger pans the canvas, + zooms it, and two"
          " fingers zoom the page, not the canvas (plan 17, Task 3)",
          json.dumps([in_view, before, swiped, zoomed, pinched, store]))
    check(tall[0] == "0px" and tall[1] == tall[2], "on a phone the editor's page is as tall as the screen, no taller"
          " (review of plan 10, M2)", json.dumps(tall))
    the_preview_stays_still(b, flow)


def _a_flow_with_a_connection(db, project_id=None, disabled=False):
    """Two steps and a connection between them, saved to UAT (design of the editor, E7)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    flow = workflows.create(db, owner, name="Connected flow", project_id=project_id)
    connection = {"from": "go", "output": "main", "to": "set", "input": "main", **({"disabled": True} if disabled else {})}
    definition = {"engine_version": 1, "settings": {}, "edges": [connection], "nodes": [
        {"id": "go", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
         "credentials": {}, "settings": {}},
        {"id": "set", "name": "Set fields", "type": "set", "type_version": 1, "position": [360, 0],
         "params": {"fields": [{"name": "a", "value": "1"}]}, "credentials": {}, "settings": {}}]}
    workflow_versions.save(db, owner, flow.id, target="uat", base_version=1, definition=definition)
    return flow.id


def _gone_for_good(db, flow_id):
    from sqlalchemy import select

    from flowyard import trash, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    workflows.delete(db, owner, flow_id)
    trash.purge(db, owner, "workflow", flow_id)


EDGES = "document.querySelectorAll('.editor-canvas .vue-flow__edge').length"
EDGE_MIDDLE = ("(r => [r.left + r.width / 2, r.top + r.height / 2])"
               "(document.querySelector('.editor-canvas .vue-flow__edge-path').getBoundingClientRect())")
EDGE_OFF = "!!document.querySelector('.editor-canvas .vue-flow__edge.step-edge-off')"
TOOLBAR = "!!document.querySelector('.edge-toolbar')"


# --- runs (design of runs, B3, B7, B12) -----------------------------------------------------------------

PICTURE = b"\x89PNG\r\n\x1a\n" + bytes(range(256))


class _PictureServer(Handler):
    """The web the walk-through's HTTP Request calls: one picture."""

    def do_GET(self):  # noqa: N802 - the name http.server calls
        if self.path.startswith("/slow"):  # a step that takes a while: a run to cancel (review of plan 16, I2)
            import time

            time.sleep(6)
        self.answer(200, PICTURE, "image/png")


def _flows_for_runs(db, port):
    """Three workflows saved to UAT: a branch (IF), a step whose expression fails, and HTTP Request
    fetching a picture from the walk-through's own server (allowed as an internal host)."""
    from sqlalchemy import select

    from flowyard import instance_settings, workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))

    def step(node_id, kind, name, params=None, x=0, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y],
                "params": params or {}, "credentials": {}, "settings": {}}

    def edge(source, target, output="main"):
        return {"from": source, "output": output, "to": target, "input": "main"}

    def saved(name, nodes, edges):
        made = workflows.create(db, owner, name=name)
        workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                               definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
        return made.id

    pair = lambda name, value: {"fields": [{"name": name, "value": value}]}  # noqa: E731

    def hooked(workflow_id):  # its UAT on, so its webhook answers (design of runs, B4)
        workflows.switch(db, owner, workflow_id, uat=True)
        return workflow_id

    instance_settings.set(db, "runs.http_allowed_hosts", "127.0.0.1")
    # A workflow that a step Run a workflow calls (plan 20): it tags what it is sent.
    tagger = saved("Tagger", [step("c", "calledByWorkflow", "Called", {"callers": "project"}),
                              step("t", "set", "Tag", pair("tagged", "yes"), 240)], [edge("c", "t")])
    flows = {
        "branch": saved("Branching flow", [
            step("m", "manualTrigger", "Start"), step("s", "set", "Number", pair("n", "{{ 5 }}"), 240),
            step("i", "if", "Big enough", {"conditions": [{"left": "{{ json.n }}", "operator": "greater", "right": "3"}]},
                 480), step("b", "set", "Big", pair("size", "big"), 720, -80),
            step("l", "set", "Small", pair("size", "small"), 720, 80)],
            [edge("m", "s"), edge("s", "i"), edge("i", "b", "true"), edge("i", "l", "false")]),
        "failing": saved("Failing flow", [step("m", "manualTrigger", "Start"),
                                          step("d", "set", "Divide", pair("x", "{{ 1 / 0 }}"), 240)], [edge("m", "d")]),
        "picture": saved("Picture flow", [step("m", "manualTrigger", "Start"),
                                          step("h", "httpRequest", "Fetch picture",
                                               {"method": "GET", "url": f"http://127.0.0.1:{port}/picture.png"}, 240)],
                         [edge("m", "h")]),
        "slow": saved("Slow flow", [step("m", "manualTrigger", "Start"),
                                    step("h", "httpRequest", "Wait a while",
                                         {"method": "GET", "url": f"http://127.0.0.1:{port}/slow"}, 240),
                                    step("s", "set", "After", pair("done", "yes"), 480)], [edge("m", "h"), edge("h", "s")]),
        "hooked": hooked(saved("Hooked flow", [step("w", "webhookTrigger", "Hook", {"path": "walk/hook", "method": "POST"}),
                                               step("s", "set", "Note", pair("noted", "{{ json.body.n }}"), 240)],
                               [edge("w", "s")])),
        # A webhook that answers through Switch, Merge and Respond to webhook (plan 18, Task 7).
        "answering": hooked(saved("Answering flow", [
            step("w", "webhookTrigger", "Hook", {"path": "walk/answer", "method": "POST", "respond": "respond_step"}),
            step("s", "switch", "Kind", {"value": "{{ json.body.kind }}", "case1": "a"}, 240),
            step("a", "set", "Is A", pair("seen", "a"), 480, -80), step("o", "set", "Other", pair("seen", "other"), 480, 80),
            step("j", "merge", "Join", {"mode": "append"}, 720),
            step("r", "respondToWebhook", "Answer", {"code": 201, "body": "all_items"}, 960)],
            [edge("w", "s"), edge("s", "a", "1"), edge("s", "o", "other"),
             {"from": "a", "output": "main", "to": "j", "input": "a"}, {"from": "o", "output": "main", "to": "j", "input": "b"},
             edge("j", "r")])),
        # A webhook that shapes its call's list with the steps of data (plan 19, Task 10).
        "shaping": hooked(saved("Shaping flow", [
            step("w", "webhookTrigger", "Hook", {"path": "walk/shape", "method": "POST", "respond": "respond_step"}),
            step("o", "splitOut", "Lines", {"field": "body.lines", "keep_other": False}, 240),
            step("s", "sort", "By price", {"field1": "p", "direction1": "desc"}, 480),
            step("l", "limit", "Top two", {"count": 2}, 720),
            step("a", "aggregate", "Together", {"mode": "items", "name": "rows"}, 960),
            step("r", "respondToWebhook", "Answer", {"code": 200, "body": "first_item"}, 1200)],
            [edge("w", "o"), edge("o", "s"), edge("s", "l"), edge("l", "a"), edge("a", "r")])),
        # A webhook whose lines go in batches of 2 to Tagger and back, then answer (plan 20, Task 8).
        "looping": hooked(saved("Looping flow", [
            step("w", "webhookTrigger", "Hook", {"path": "walk/loop", "method": "POST", "respond": "respond_step"}),
            step("o", "splitOut", "Lines", {"field": "body.lines", "keep_other": False}, 280),
            step("l", "loop", "In twos", {"batch_size": 2}, 560),
            step("r", "runWorkflow", "Tag them", {"workflow": tagger, "send": "all", "wait": True}, 880),
            step("a", "aggregate", "Together", {"mode": "items", "name": "rows"}, 880, 200),
            step("p", "respondToWebhook", "Answer", {"code": 200, "body": "first_item"}, 1160, 200)],
            [edge("w", "o"), edge("o", "l"), edge("l", "r", "batch"),
             {"from": "r", "output": "main", "to": "l", "input": "back"}, edge("l", "a", "done"), edge("a", "p")])),
        # A webhook whose next step fails, and a step On error of its own (plan 17, Action on failure).
        "guarded": saved("Guarded flow", [step("w", "webhookTrigger", "Hook", {"path": "walk/guarded", "method": "POST"}),
                                          step("d", "set", "Divide", pair("x", "{{ 1 / 0 }}"), 240),
                                          step("o", "errorTrigger", "Oops", None, 0, 200),
                                          step("t", "set", "Tell", pair("failed", "{{ json.execution.error_step }}"), 240, 200)],
                         [edge("w", "d"), edge("o", "t")]),
    }
    # The viewer reads the failing flow (granted; review of plan 16, M18: a reader in the browser).
    from flowyard import workflow_members

    viewer = db.scalar(select(User).where(User.email == VIEWER[1]))
    workflow_members.add(db, owner, flows["failing"], user_id=viewer.id, role="viewer")
    return flows


def _production_on(db, workflow_id):
    from sqlalchemy import select

    from flowyard import workflows
    from flowyard.models import User

    workflows.switch(db, db.scalar(select(User).where(User.email == EMAIL)), workflow_id, production=True)


def _action_run(db, workflow_id):
    """The run of an Action on failure of the workflow: [its start step, the failed run's trigger and state]."""
    from sqlalchemy import select

    from flowyard.models import Execution

    run = db.scalar(select(Execution).where(Execution.workflow_id == workflow_id, Execution.trigger_type == "errorTrigger",
                                            Execution.error_of_execution_id.is_not(None)))
    failed = db.get(Execution, run.error_of_execution_id) if run else None
    return [run.start_node_id, failed.trigger_type, failed.status] if run else None


RUN_LINK = "#run-result[open] [data-run-result-link]:not([hidden])"


def _run_in_the_window(b, selector):
    """Press Run on the workflow's page: it answers in a window (plan 28b); the address of the run it started."""
    press(b, selector)
    loaded(b, f"!!document.querySelector('{RUN_LINK}')")
    return b.js(f"document.querySelector('{RUN_LINK}').getAttribute('href')")


def _run_from_the_page(b, flow):
    """The workflow's page: Run (its UAT version) in its window, then Open the run: the page of the run."""
    b.goto(base + f"/workflows/{flow}")
    b.goto(base + _run_in_the_window(b, f"form[action='/workflows/{flow}/runs'] button[type=submit]"))


def runs_of_a_workflow(b):
    """Design of runs in the browser: Run in the editor marks the steps as they ran, the IF's branch
    that carried the item and the one that did not, and the step's window shows what came in and went
    out; the page of a run that failed opens on the failed step with its error; HTTP Request's
    picture is a file to download with a preview; without JavaScript the run's page lists the steps."""
    theme = b.js("document.documentElement.dataset.theme")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PictureServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        flows = _in_the_database(lambda db: _flows_for_runs(db, server.server_address[1]))
        b.viewport(WIDE, HEIGHT)
        b.goto(base + f"/workflows/{flows['branch']}/editor")
        loaded(b, f"{STEPS} === 5")
        press(b, "[data-run-button]")
        # the end of the run (a queued run marks every step as not reached yet)
        until(b, f"{STATUS}.includes('hotový') || {STATUS}.includes('selhal')", timeout=20)
        marks = b.js("Object.fromEntries([...document.querySelectorAll('.editor-canvas [data-step]')]"
                     ".map(e => [e.dataset.step, e.dataset.runStatus]))")
        edges = b.js("[document.querySelectorAll('.editor-canvas .vue-flow__edge.step-edge-ran').length,"
                     " document.querySelectorAll('.editor-canvas .vue-flow__edge.step-edge-idle').length]")
        check(marks == {"m": "success", "s": "success", "i": "success", "b": "success", "l": "skipped"} and edges == [3, 1]
              and "hotový" in b.js(STATUS),
              "Run in the editor marks every step as it ran and the IF's branch that carried the item",
              json.dumps([marks, edges, b.js(STATUS)], ensure_ascii=False))
        look(b, "the editor after a run", "editor-run", theme, WIDE)
        open_step(b, ".editor-canvas [data-step=b]")
        # both views, the input and the output (a busy machine drew the second one later: 30. 11., PostgreSQL)
        until(b, "document.querySelectorAll('.settings-window .items-view').length === 2"
                 " && document.querySelectorAll('.settings-window .items-view')[1].textContent.includes('big')", timeout=15)
        data = b.js("[...document.querySelectorAll('.settings-window .items-view')].map(v => v.textContent)")
        check(len(data) == 2 and "Položky: 1" in data[0] and "big" in data[1] and "5" in data[1],
              "the step's window shows what came into it and went out in the run", json.dumps(data, ensure_ascii=False))
        look(b, "the step's window with the data of the run", "editor-run-data", theme, WIDE)
        # Pinned data (plan 30, Task 4): the output pinned in the page, marked on the canvas, unpinned again.
        press(b, ".settings-window [data-pin]")
        pinned = until(b, "!!document.querySelector('.settings-window [data-pinned]')"
                          " && !!document.querySelector('.editor-canvas .step-mark-pinned[data-step=b]')", timeout=10)
        look(b, "a pinned step", "editor-pinned", theme, WIDE)
        b.key("Escape", "Escape", 27)
        press(b, ".editor-canvas [data-unmark=b]")  # one click on the canvas's label (review of plan 30, M7)
        unpinned = until(b, "!document.querySelector('.editor-canvas .step-mark-pinned')", timeout=5)
        check(pinned and unpinned, "a step's output pins in the editor, marked on the canvas, and one click on the "
                                   "label unpins it (plan 30)", json.dumps([pinned, unpinned]))
        # A field of the input into a parameter (plan 18, Task 10): Insert puts {{ json.n }} where the focus was
        # last; the data of an earlier step gives origin["Number"].n, each item its own; Undo takes both back.
        rows = "document.querySelectorAll('.settings-window [data-param=conditions] .settings-row input')"
        open_step(b, ".editor-canvas [data-step=i]")
        until(b, "!!document.querySelector('.settings-window [data-step-data=i] [data-items-view]')", timeout=10)
        press(b, ".settings-window [data-step-data=i] [data-items-view=schema]")
        until(b, "!!document.querySelector('.settings-window [data-insert=n]')", timeout=5)
        before_insert = b.js(f"[...{rows}].map(e => e.value)")
        b.js(f"(() => {{ const e = {rows}[1]; e.focus(); e.select(); }})()")
        press(b, ".settings-window [data-insert=n]")
        b.js("(() => { const s = document.querySelector('[data-step-source]'); s.value = 's';"
             " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        until(b, "!!document.querySelector('.settings-window [data-insert=n]') && "
                 "document.querySelector('[data-step-source]').value === 's'", timeout=5)
        b.js(f"(() => {{ const e = {rows}[0]; e.focus(); e.select(); }})()")
        press(b, ".settings-window [data-insert=n]")
        inserted = b.js(f"[...{rows}].map(e => e.value)")
        press(b, ".settings-window [data-step-data=i] [data-items-view=table]")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        for _ in range(2):
            b.key("z", "KeyZ", 90, modifiers=2)
        open_step(b, ".editor-canvas [data-step=i]")
        until(b, "!!document.querySelector('.settings-window [data-param=conditions]')", timeout=10)
        undone = b.js(f"[...{rows}].map(e => e.value)")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        check(inserted == ['{{ origin["Number"].n }}', "{{ json.n }}"] and undone == before_insert,
              "Insert puts a field of the input, or of an earlier step, into a parameter as an expression, and Undo "
              "takes it back (plan 18)", json.dumps([before_insert, inserted, undone], ensure_ascii=False))
        # Run to a step (plan 19, Task 3): the bar's Run to this step takes Start's data from the last run (↺),
        # runs Number, and stops there; the IF after it is not reached.
        b.click(".editor-canvas [data-step=s]")
        loaded(b, "!!document.querySelector('[data-step-run-to]')")
        press(b, "[data-step-run-to]")
        until(b, "!!document.querySelector('.editor-canvas [data-step=m] .step-run-reused') && "
                 "document.querySelector('.editor-canvas [data-step=s]').dataset.runStatus === 'success'", timeout=15)
        to_step = b.js("[...document.querySelectorAll('.editor-canvas [data-step]')].map(e => [e.dataset.step, e.dataset.runStatus,"
                       " !!e.querySelector('.step-run-reused')])")
        check(to_step == [["m", "success", True], ["s", "success", False], ["i", "unreached", False],
                          ["b", "unreached", False], ["l", "unreached", False]],
              "Run to this step takes the start's data from the last run, runs the step and stops there (plan 19)",
              json.dumps(to_step))
        for width in (WIDE, PHONE):
            b.viewport(width, HEIGHT)
            look(b, "Run to this step: data from the last run (↺)", "editor-run-to", theme, width)
        b.viewport(WIDE, HEIGHT)
        # A run's address is the editor on the tab Runs (plan 16): its list, its canvas with the items on
        # the connections in words, and a click on a step opens its window with that run's data.
        b.goto(base + f"/workflows/{flows['failing']}")
        failed_at = _run_in_the_window(b, f"form[action='/workflows/{flows['failing']}/runs'] button[type=submit]")
        until(b, "document.querySelector('[data-run-result-text]').textContent.includes('selhal')", timeout=20)
        window_said = b.js("document.querySelector('[data-run-result-text]').textContent")
        look(b, "the window of a run that failed", "workflow-run-failed-window", theme, WIDE)
        check("selhal v kroku Divide" in window_said, "Run on the workflow's page says in its window at which step the run"
              " failed and why (plan 28b)", window_said)
        b.goto(base + failed_at)
        until(b, "!!document.querySelector('.run-pane .run-canvas [data-run-status=error]')", timeout=20)
        tab = b.js("(document.querySelector('[data-tab][aria-current=page]') || {}).dataset?.tab")
        line = b.js("document.querySelector('[data-run-line]').textContent")
        listed = b.js("document.querySelectorAll('.runs-list [data-run-pick]').length")
        check(tab == "runs" and "nešlo vyhodnotit" in line and listed >= 1,
              "a run's address opens the editor on the tab Runs with the run's line and the list of runs",
              json.dumps([tab, line, listed], ensure_ascii=False))
        # Runs and Insights in the head of the workflow's page (the owner, 28. 11.; plan 17, Task 4).
        the_run = b.js("location.pathname")
        b.goto(base + f"/workflows/{flows['failing']}")
        heads = [b.js("[...document.querySelectorAll('.page-actions > a.btn, .page-actions > button.btn, .page-actions > form button')]"
                      ".map(e => e.textContent.trim())"),
                 b.js("!!document.querySelector('.runs-card') && document.querySelector('.runs-card').offsetParent !== null")]
        press(b, ".page-actions [data-dialog=runs-window]")  # the editor's tab Runs framed in a window (plans 28b, 28c)
        modal(b, "runs-window")
        frame = "document.querySelector('#runs-window .runs-frame').contentDocument"
        until(b, f"!!({frame}) && !!({frame}).querySelector('.runs-list [data-run-pick]')", timeout=20)
        heads.append(b.js(f"({frame}).querySelectorAll('.runs-list [data-run-pick]').length > 0 ? 'window' : ''"))
        b.js(f"({frame}).querySelector('.runs-list [data-run-pick]').click()")  # a whole row: its flow beside it
        until(b, f"!!({frame}).querySelector('.run-pane .run-canvas [data-run-status]')", timeout=20)
        heads.append(b.js(f"[!({frame}).querySelector('.editor-bar'), ({frame}).location.search.includes('embed=1')]"))
        look(b, "the window of the runs on the workflow's page", "workflow-runs-window", theme, WIDE)
        b.js(f"({frame}).dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape', bubbles: true}}))")
        heads[-1].append(b.js("!document.querySelector('#runs-window[open]')"))  # Escape in the frame closes it
        b.goto(base + f"/workflows/{flows['failing']}")
        press(b, f".page-actions a[href='/insights?workflow={flows['failing']}']")
        loaded(b, "location.pathname === '/insights'")
        heads.append(b.js("location.search"))
        check(heads[0][:3] == ["Spustit v UAT", "Běhy", "Insights"] and heads[1] is False and heads[2] == "window"
              and heads[3] == [True, True, True] and heads[4] == f"?workflow={flows['failing']}",
              "the workflow's page has Run, Runs and Insights in its head and no card of runs; Runs opens a window with"
              " the editor's runs (a row shows its flow, no editor bar), Insights the insights (plans 17, 28b, 28c)",
              json.dumps(heads, ensure_ascii=False))
        b.goto(base + the_run)
        until(b, "!!document.querySelector('.run-pane .run-canvas [data-run-status=error]')", timeout=20)
        b.click(".run-pane .run-canvas [data-step=d]")
        until(b, "!!document.querySelector('.settings-window [data-step-data=d] .settings-problem')", timeout=10)
        window_parts = b.js("""[[...document.querySelectorAll('.settings-window .settings-pane h3')].map(e => e.textContent.trim()),
          (document.querySelector('.settings-window [data-step-state]') || {}).textContent,
          document.querySelector('.settings-window .settings-problem').textContent,
          !document.querySelector('.settings-window #settings-name, .settings-window [data-remove-step]')]""")
        check(window_parts[0][0].upper().startswith("VSTUP") and window_parts[0][-1].upper().startswith("VÝSTUP")
              and "Selhal" in (window_parts[1] or "") and "položka 1" in window_parts[2] and window_parts[3],
              "a click on the failed step opens its window: what came in on the left, how it ended on the right, read only",
              json.dumps(window_parts, ensure_ascii=False))
        look(b, "the step's window of a run", "run-step-window", theme, WIDE)
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")  # wherever the focus was
        failed_run = b.js("location.pathname")
        look(b, "the tab Runs with a failed run", "run-failed", theme, WIDE)
        # A phone that opens the run (not a wide page made narrow): all its steps in view (review M15, M18).
        b.phone(360, 740)
        try:
            b.goto(base + failed_run)
            until(b, "!!document.querySelector('.run-pane .run-canvas [data-run-status=error]')", timeout=20)
            b.js("new Promise((done) => setTimeout(done, 400))")
            inside = b.js("""(() => { const box = document.querySelector('.run-pane .run-canvas').getBoundingClientRect();
              return [...document.querySelectorAll('.run-pane .vue-flow__node')].every((node) => {
                const r = node.getBoundingClientRect();
                return r.left >= box.left - 1 && r.right <= box.right + 1 && r.top >= box.top - 1 && r.bottom <= box.bottom + 1; }); })()""")
            look(b, "the tab Runs with a failed run on a phone", "run-failed", theme, 360)
        finally:
            b.desktop(WIDE, HEIGHT)
        check(inside, "on a 360 px phone the run's canvas opens with all its steps in view")
        # A reader of the workflow: the tab Runs read only, and a step opens by the keyboard (review M12).
        reader = _fresh_browser()
        reader.goto(base + "/login")
        sign_in(reader, VIEWER[1], VIEWER_PASSWORD)
        reader.goto(base + failed_run)
        until(reader, "!!document.querySelector('.run-pane .run-canvas [data-run-status=error]')", timeout=20)
        reader.js("document.querySelector('.run-pane .vue-flow__node[data-id=d]').focus()")
        reader.key("Enter", "Enter", 13)
        until(reader, "!!document.querySelector('.settings-window [data-step-data=d]')", timeout=10)
        alone = reader.js("[!!document.querySelector('[data-run-cancel], .settings-window [data-remove-step], .settings-window [data-insert], .settings-window [data-run-here]'),"
                          " !!document.querySelector('.settings-window input:not([readonly]):not([disabled]),"
                          " .settings-window select:not([disabled]):not([data-step-source]),"  # which step's data: a view
                          " .settings-window textarea:not([readonly])')]")
        check(alone == [False, False], "a reader opens a run's step by the keyboard, and nothing in it can be changed",
              json.dumps(alone))
        reader.key("Escape", "Escape", 27)
        until(reader, "!document.querySelector('.settings-window')", timeout=5)
        reader.js("document.querySelector('.run-pane .vue-flow__node[data-id=m]').focus()")
        reader.key("Enter", "Enter", 13)
        until(reader, "!!document.querySelector('.settings-window [data-failure-text]')", timeout=10)
        read_only = reader.js("[document.querySelector('[data-failure-text]').textContent.trim(),"
                              " document.querySelectorAll('.settings-window input[type=radio]').length]")
        check(read_only == ["Žádné", 0], "a reader sees the start step's Action on failure as words (plan 17)",
              json.dumps(read_only, ensure_ascii=False))
        # The other steps of design 0.1 (plan 18, Task 7): the store lists them, and a flow of Switch, Merge
        # and Respond to webhook answers its call with its own code and items.
        b.goto(base + f"/workflows/{flows['answering']}/editor")
        loaded(b, f"{STEPS} === 6")
        press(b, "[data-add-step]")
        loaded(b, "!!document.querySelector('.store')")
        listed = b.js("[...document.querySelectorAll('.store [data-step-type]')].map(e => e.dataset.stepType)")
        b.key("Escape", "Escape", 27)
        handles = b.js("[...document.querySelectorAll('.editor-canvas [data-step=j] .step-in-label')].map(e => e.textContent.trim())")
        look(b, "a flow with Switch, Merge and Respond to webhook", "editor-more-steps", theme, WIDE)
        answered = httpx.post(base + "/webhook-uat/walk/answer", json={"kind": "a"}, timeout=70)
        check({"noOp", "stopAndError", "filter", "switch", "wait", "merge", "respondToWebhook"} <= set(listed)
              and handles == ["A", "B"] and answered.status_code == 201
              and [row.get("seen") for row in answered.json()] == ["a"],
              "the store lists the new steps, Merge shows its inputs A and B, and Switch, Merge and Respond to "
              "webhook answer a call with their own code and items (plan 18)",
              json.dumps([listed, handles, answered.status_code, answered.text[:200]], ensure_ascii=False))
        # The steps of data and of files (plan 19, Task 10): the store lists them, and a flow of them answers.
        shaped = httpx.post(base + "/webhook-uat/walk/shape", json={"lines": [{"p": 3}, {"p": 9}, {"p": 1}]}, timeout=70)
        new_steps = {"sort", "limit", "removeDuplicates", "renameKeys", "splitOut", "aggregate", "summarize", "dateTime",
                     "crypto", "toFile", "fromFile", "xml", "html", "markdown", "compression"}
        check(new_steps <= set(listed) and shaped.status_code == 200 and shaped.json() == {"rows": [{"p": 9}, {"p": 3}]},
              "the store lists the steps of data and files, and Split out, Sort, Limit and Aggregate shape a call (plan 19)",
              json.dumps([sorted(new_steps - set(listed)), shaped.status_code, shaped.text[:200]]))
        # Loop in batches and Run a workflow (plan 20): the store lists them; three lines go in twos to Tagger
        # and come back tagged; the run's canvas says the batches (×2).
        looped = httpx.post(base + "/webhook-uat/walk/loop", json={"lines": [{"p": 1}, {"p": 2}, {"p": 3}]}, timeout=70)
        control = {"loop", "runWorkflow", "calledByWorkflow"}
        check(control <= set(listed) and looped.status_code == 200
              and looped.json() == {"rows": [{"p": 1, "tagged": "yes"}, {"p": 2, "tagged": "yes"}, {"p": 3, "tagged": "yes"}]},
              "the store lists the steps of flow control, and a loop in twos runs another workflow for each batch (plan 20)",
              json.dumps([sorted(control - set(listed)), looped.status_code, looped.text[:200]]))
        b.goto(base + f"/workflows/{flows['looping']}/editor?runs=1")
        until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=r][data-run-status=success]')", timeout=15)
        times = b.js("[...document.querySelectorAll('.run-pane .run-canvas [data-step]')]"
                     ".map(e => [e.dataset.step, (e.querySelector('.step-run-times') || {}).textContent || ''])")
        check(dict(times).get("r") == "×2" and dict(times).get("l") == "×2" and dict(times).get("a") == "",
              "the run's canvas says how many batches a loop and its steps ran (plan 20)", json.dumps(times))
        for width in (WIDE, PHONE):
            b.viewport(width, HEIGHT)
            look(b, "a run of a loop in batches", "editor-run-loop", theme, width)
        b.viewport(WIDE, HEIGHT)
        # The preview of an expression (plan 18, Task 9): in that run, Switch's value gives "a".
        b.goto(base + f"/workflows/{flows['answering']}/editor?runs=1")
        until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=s][data-run-status=success]')", timeout=15)
        b.click(".run-pane .run-canvas [data-step=s]")
        shown = until(b, "(document.querySelector('[data-preview=value]') || {}).textContent?.includes('Výsledek: a')", timeout=10)
        check(shown, "a parameter with an expression shows what it gave in the run (plan 18)",
              b.js("(document.querySelector('[data-preview=value]') || {}).textContent || ''"))
        b.key("Escape", "Escape", 27)
        # The addresses of a Webhook step (plan 18): test, UAT (on) and production (off), Copy, and Listen:
        # a call of the test address runs the editor's content and the canvas shows that run.
        b.goto(base + f"/workflows/{flows['hooked']}/editor")
        loaded(b, f"{STEPS} === 2")
        open_step(b, ".editor-canvas [data-step=w]")
        until(b, "!!document.querySelector('.settings-window [data-addresses]')", timeout=10)
        shown = b.js("[...document.querySelectorAll('[data-address]')].map(row => [row.dataset.address,"
                     " row.querySelector('input').value, !!row.querySelector('.badge')])")
        press(b, "[data-copy=uat]")
        until(b, "document.querySelector('[data-copy=uat]').textContent.includes('Zkopírováno')", timeout=3)
        copied = b.js("document.querySelector('[data-copy=uat]').textContent.trim()")
        press(b, "[data-listen]")
        until(b, "!!document.querySelector('[data-listening]')", timeout=5)
        look(b, "a Webhook step's addresses while it listens", "editor-webhook-addresses", theme, WIDE)
        tested = httpx.post(base + "/webhook-test/walk/hook", json={"n": 9}, timeout=10).status_code
        heard = until(b, "document.querySelectorAll('.editor-canvas [data-run-status=success]').length === 2", timeout=15)
        listening_after = b.js("!!document.querySelector('[data-listening]')")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        check(shown == [["test", base + "/webhook-test/walk/hook", False], ["uat", base + "/webhook-uat/walk/hook", False],
                        ["production", base + "/webhook/walk/hook", True]] and copied == "Zkopírováno."
              and tested == 202 and heard and not listening_after,
              "a Webhook step shows its test, UAT and production addresses; Listen and a call of the test address "
              "run the editor's content and the canvas shows it (plan 18)",
              json.dumps([shown, copied, tested, heard, listening_after], ensure_ascii=False))
        # Run with a Webhook start listens (plan 19, Task 1): in the editor, and from the workflow's page.
        b.goto(base + f"/workflows/{flows['hooked']}")
        press(b, f".page-actions a[href='/workflows/{flows['hooked']}/editor?listen=w']")
        listened = until(b, "!!document.querySelector('[data-listening-bar]')", timeout=10)
        bar = b.js("(document.querySelector('[data-listening-bar]') || {}).textContent || ''")
        clean = b.js("!location.search.includes('listen')")
        called = httpx.post(base + "/webhook-test/walk/hook", json={"n": 11}, timeout=10).status_code
        ran = until(b, "!document.querySelector('[data-listening-bar]') && "
                       "document.querySelectorAll('.editor-canvas [data-run-status=success]').length === 2", timeout=15)
        press(b, "[data-run-button]")
        again = until(b, "!!document.querySelector('[data-listening-bar]')", timeout=5)
        press(b, "[data-listening-stop]")
        stopped = until(b, "!document.querySelector('[data-listening-bar]')", timeout=5)
        check(listened and "/webhook-test/walk/hook" in bar and clean and called == 202 and ran and again and stopped,
              "Run with a Webhook start listens on the test address, from the editor and from the workflow's page, "
              "and a call runs the flow (plan 19)", json.dumps([listened, bar, clean, called, ran, again, stopped], ensure_ascii=False))
        # With data pinned to that start Run waits for nobody (the owner, 31. 12. 2026); unpinned it listens again.
        open_step(b, ".editor-canvas [data-step=w]")
        loaded(b, "!!document.querySelector('.settings-window [data-pin]')")
        press(b, ".settings-window [data-pin]")
        kept = until(b, "!!document.querySelector('.settings-window [data-pinned]')", timeout=10)
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        press(b, "[data-run-button]")
        at_once = until(b, "!!document.querySelector('.editor-canvas [data-step=w] .step-run-reused')"  # and its end: until then Run is Stop
                           f" && !!document.querySelector('.editor-canvas [data-step=s] .step-run-done') && {STATUS}.includes('hotový')", timeout=15)
        waits = b.js("!!document.querySelector('[data-listening-bar]')")
        press(b, ".editor-canvas [data-unmark=w]")
        until(b, "!document.querySelector('.editor-canvas .step-mark-pinned')", timeout=5)
        press(b, "[data-run-button]")
        listens = until(b, "!!document.querySelector('[data-listening-bar]')", timeout=5)
        check(kept and at_once and not waits and listens, "Run takes the data pinned to a Webhook start and does not wait for a call, "
              "until they are unpinned", json.dumps([kept, at_once, waits, listens, b.js(STATUS)], ensure_ascii=False))
        # pinned while it listens: the next Run takes the data, and nothing listens any more
        open_step(b, ".editor-canvas [data-step=w]")
        loaded(b, "!!document.querySelector('.settings-window [data-pin-last]')")
        press(b, ".settings-window [data-pin-last]")
        until(b, "!!document.querySelector('.settings-window [data-pinned]')", timeout=10)
        press(b, ".settings-window [data-run-here-more]")
        loaded(b, "!!document.querySelector('.settings-window [data-run-here-all]')")
        press(b, ".settings-window [data-run-here-all]")
        taken = until(b, f"{STATUS}.includes('hotový') && !document.querySelector('[data-listening-bar]')", timeout=15)
        b.js(f"fetch('/api/v1/workflows/{flows['hooked']}/test-webhook').then((one) => one.json()).then((said) => {{ window.stillListens = said.listening; }})")
        until(b, "window.stillListens !== undefined", timeout=5)
        check(taken and b.js("window.stillListens") is False, "a run that takes pinned data ends the listening", json.dumps([taken, b.js("window.stillListens"), b.js(STATUS)], ensure_ascii=False))
        press(b, ".settings-window [data-unpin]")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        # Action on failure (plan 17, Task 8): the start step's window offers the flow's step On error;
        # chosen and saved to production, a failing production call runs it.
        guarded = flows["guarded"]
        b.goto(base + f"/workflows/{guarded}/editor")
        loaded(b, f"{STEPS} === 4")
        open_step(b, ".editor-canvas [data-step=w]")
        until(b, "!!document.querySelector('.settings-window [data-failure-action]')", timeout=10)
        offered = b.js("[document.querySelector('[data-failure-action] legend').textContent.trim(),"
                       " [...document.querySelectorAll('[data-failure-action] input[type=radio]')]"
                       ".map(r => r.value + (r.checked ? '*' : '') + (r.disabled ? '-' : ''))]")
        press(b, "[data-failure-action] input[value=step]")
        until(b, "!!document.querySelector('[data-failure-step]')", timeout=5)
        chosen = b.js("document.querySelector('[data-failure-step]').selectedOptions[0].textContent.trim()")
        for width in (WIDE, PHONE):
            b.viewport(width, HEIGHT)
            look(b, "the start step's Action on failure", "editor-failure-action", theme, width)
        b.viewport(WIDE, HEIGHT)
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        # The open window shows a changed setting at once: Retries make their wait editable (the window
        # was given the same node, so it kept what it opened with; found with plan 17's check above).
        open_step(b, ".editor-canvas [data-step=d]")
        until(b, "!!document.querySelector('.settings-window [data-step-tab=settings]')", timeout=10)
        press(b, "[data-step-tab=settings]")
        retries = "(value) => { const e = document.getElementById('setting-retry'); e.value = value; e.dispatchEvent(new Event('change', {bubbles: true})); }"
        b.js(f"({retries})('2')")
        wait_open = until(b, "!document.getElementById('setting-wait').readOnly", timeout=5)
        b.js(f"({retries})('0')")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        check(wait_open, "Retries make their wait editable at once in the open window (review of plan 17)")
        save_to(b, "production")
        loaded(b, f"{STATUS}.includes('do produkce')")  # version 3: the flow came with versions 1 and 2
        _in_the_database(lambda db: _production_on(db, guarded))
        called = httpx.post(base + "/webhook/walk/guarded", json={}, timeout=10).status_code
        deadline, ran = time.time() + 20, None
        while ran is None and time.time() < deadline:
            ran = _in_the_database(lambda db: _action_run(db, guarded))
            if ran is None:
                time.sleep(0.3)
        check(offered[0] == "Akce při chybě" and offered[1][:2] == ["none*", "step"] and chosen == "Oops"
              and called == 202 and ran == ["o", "webhookTrigger", "error"],
              "a start step's Action on failure runs the flow's step On error when a production call fails (plan 17)",
              json.dumps([offered, chosen, called, ran], ensure_ascii=False))
        # A run that takes a while: Cancel on its line stops it (review I2).
        _run_from_the_page(b, flows["slow"])
        until(b, "!!document.querySelector('[data-run-cancel]')", timeout=15)
        press(b, "[data-run-cancel]")
        until(b, "document.querySelector('[data-run-line]').textContent.includes('Zastaven')"
                 " || document.querySelector('[data-run-line]').textContent.includes('Hotovo')", timeout=20)
        line = b.js("document.querySelector('[data-run-line]').textContent")
        check("Zastaven" in line and not b.js("!!document.querySelector('[data-run-cancel]')"),
              "Cancel on a running run's line stops it", line)
        _run_from_the_page(b, flows["picture"])
        until(b, "document.querySelectorAll('.run-pane .run-canvas [data-run-status=success]').length === 2", timeout=20)
        for _attempt in range(3):  # a click while the canvas still fits itself into view can miss (as open_step)
            b.click(".run-pane .run-canvas [data-step=h]")
            if until(b, "!!document.querySelector('.settings-window')", timeout=3):
                break
        loaded(b, "!!document.querySelector('.settings-window .items-file a[download]')")
        fetch_file = ("(async () => { const link = document.querySelector('.settings-window .items-file a[download]');"
                      " const answer = await fetch(link.href); const bytes = new Uint8Array(await answer.arrayBuffer());"
                      " return [answer.status, answer.headers.get('content-type'), answer.headers.get('content-disposition'),"
                      " bytes.length, !!document.querySelector('.settings-window .items-preview')]; })()")
        got = b.js(fetch_file)
        check(got[:2] == [200, "image/png"] and got[2].startswith("attachment") and got[3] == len(PICTURE) and got[4],
              "HTTP Request's picture is a file of the run: Download and a preview", json.dumps(got))
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        # The same after Run in the tab Editor (review I1: the links led to the editor's page).
        b.goto(base + f"/workflows/{flows['picture']}/editor")
        loaded(b, f"{STEPS} === 2")
        press(b, "[data-run-button]")
        until(b, f"{STATUS}.includes('hotový')", timeout=20)
        open_step(b, ".editor-canvas [data-step=h]")
        until(b, "!!document.querySelector('.settings-window .items-file a[download]')", timeout=10)
        got = b.js(fetch_file)
        check(got[:2] == [200, "image/png"] and got[3] == len(PICTURE) and got[4],
              "after Run in the tab Editor a step's file downloads and its picture shows", json.dumps(got))
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        # The editor's tab Runs (M10): a call of the UAT webhook is its newest run, drawn with its items.
        called = httpx.post(base + "/webhook-uat/walk/hook", json={"n": 7}, timeout=10).status_code
        b.goto(base + f"/workflows/{flows['hooked']}/editor")
        loaded(b, f"{STEPS} === 2")
        press(b, "[data-tab=runs]")
        until(b, "!!document.querySelector('[data-run-pick]') && "
                 "document.querySelectorAll('.run-pane .editor-canvas [data-run-status=success]').length === 2", timeout=10)
        label = b.js("document.querySelector('[data-run-pick]').textContent.trim()")
        picked = b.js("[...document.querySelectorAll('.run-pane .editor-canvas [data-step]')].map(e => e.dataset.runStatus)")
        carried = b.js("[...document.querySelectorAll('.run-pane [data-edge-count]')].map(e => e.textContent.trim())")
        check(called == 202 and "Webhook" in label and picked == ["success", "success"] and carried == ["1 položka"],
              "a call of the UAT webhook is the newest run of the tab Runs, drawn with its steps and the items on "
              "its connection in words", json.dumps([called, label, picked, carried], ensure_ascii=False))
        press(b, "[data-tab=runs]")  # again: the newest run stays (review I3)
        until(b, "!!document.querySelector('.run-pane [data-run-line]') && !document.querySelector('.runs-empty')", timeout=5)
        b.click(".run-pane .editor-canvas [data-step=s]")
        output = ".settings-window .settings-pane:last-child"
        until(b, f"!!document.querySelector('{output} [data-items-view=schema]')", timeout=10)
        b.click(f"{output} [data-items-view=schema]")
        until(b, f"!!document.querySelector('{output} .items-schema')", timeout=5)
        schema = b.js(f"document.querySelector('{output} .items-schema').textContent")
        b.click(f"{output} [data-items-view=json]")
        until(b, f"!!document.querySelector('{output} .items-json')", timeout=5)
        as_json = b.js(f"document.querySelector('{output} .items-json').textContent")
        b.click(f"{output} [data-items-view=table]")  # the view stays for the others
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        b.js("history.back()")
        until(b, "document.querySelector('[data-tab=edit]').getAttribute('aria-current') === 'page'", timeout=5)
        check("noted" in schema and '"noted"' in as_json,
              "a step's output as its schema and as JSON, and Back returns to the tab Editor", schema[:200])
        # A step selected before a switch of tabs is not deleted by Delete after it (review I5).
        loaded(b, f"{STEPS} === 2 && !!document.querySelector('.editor-canvas [data-step=s]')")  # drawn again after Back
        open_step(b, ".editor-canvas [data-step=s]")
        until(b, "!!document.querySelector('.settings-window')", timeout=5)
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
        press(b, "[data-tab=runs]")
        until(b, "!!document.querySelector('.run-pane')", timeout=5)
        press(b, "[data-tab=edit]")
        loaded(b, f"{STEPS} === 2")
        b.click(".editor-status")
        b.key("Delete", "Delete", 46)
        b.js("new Promise((done) => setTimeout(done, 300))")
        kept = b.js(STEPS)
        check(kept == 2, "after a switch of tabs Delete removes no step that is not shown selected", str(kept))
        # Tidy up (plan 16): the steps laid out again, one change, and one Undo restores them.
        where = "[...document.querySelectorAll('.editor-canvas .vue-flow__node')].map(e => e.style.transform).join(' | ')"
        before = b.js(where)
        press(b, "[data-tidy]")
        until(b, f"{where} !== {json.dumps(before)}", timeout=5)
        tidied = b.js(where)
        b.key("z", "KeyZ", 90, modifiers=2)
        until(b, f"{where} === {json.dumps(before)}", timeout=5)
        check(tidied != before and b.js(where) == before, "Tidy up lays the steps out again, and one Undo puts them back",
              json.dumps([before, tidied]))
        # Insights (plans 14, 30): the UAT run counts in UAT; the menu has the item.
        b.goto(base + "/insights?period=24h&environment=uat")
        loaded(b, "!!document.querySelector('.insights-summary')")
        numbers = b.js("[...document.querySelectorAll('.insights-summary dd')].map(e => e.textContent.trim())")
        current = b.js("(document.querySelector('nav.menu a[aria-current=page]') || {}).getAttribute?.('href')")
        check(len(numbers) >= 5 and int(numbers[0]) >= 1 and current == "/insights",
              "insights count the UAT webhook's run in UAT, and the menu marks Insights",
              json.dumps([numbers, current], ensure_ascii=False))
        b.scripts(False)
        try:
            b.goto(base + failed_run)
            listed = b.js("[...document.querySelectorAll('.run-steps .run-step h3')].map(e => e.textContent.trim())")
            said = b.js("(document.querySelector('.run-step-problem') || {textContent: ''}).textContent")
        finally:
            b.scripts(True)
        check(listed == ["Start", "Divide"] and "nešlo vyhodnotit" in said,
              "without JavaScript the page of a run lists its steps with the error", json.dumps([listed, said],
                                                                                              ensure_ascii=False))
    finally:
        server.shutdown()
        server.server_close()
    errors.fresh(b)


def the_connection_toolbar(b):
    """Design of the editor, E7: a click on a connection shows Turn off and Delete at it; turned
    off it is dashed and the button turns it on; Delete takes it away and Ctrl+Z brings it back; on a
    phone a tap shows the toolbar, its buttons big enough for a finger."""
    theme = b.js("document.documentElement.dataset.theme")
    flow = _in_the_database(_a_flow_with_a_connection)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{EDGES} === 1")
    b.click_at(*b.js(EDGE_MIDDLE))
    loaded(b, TOOLBAR)
    labels = b.js("[...document.querySelectorAll('.edge-toolbar button')].map(e => e.getAttribute('aria-label'))")
    b.click(".edge-toolbar [data-edge-switch]")
    loaded(b, EDGE_OFF)
    turned = b.js("document.querySelector('.edge-toolbar [data-edge-switch]').getAttribute('aria-label')")
    look(b, "a connection turned off, with its toolbar", "editor-connection", theme, WIDE)
    b.click(".edge-toolbar [data-edge-switch]")
    loaded(b, f"!{EDGE_OFF}")
    b.click(".edge-toolbar [data-edge-remove]")
    loaded(b, f"{EDGES} === 0")
    b.key("z", "KeyZ", 90, modifiers=2)
    loaded(b, f"{EDGES} === 1")
    loaded(b, TOOLBAR)  # back selected, with its toolbar (review of plan 10, M1)
    pressed = b.js("document.querySelector('.edge-toolbar [data-edge-switch]').hasAttribute('aria-pressed')")
    check(labels == ["Vypnout spojení", "Odstranit spojení"] and turned == "Zapnout spojení" and not pressed,
          "a click on a connection shows Turn off and Delete; turned off it is dashed and the button turns it on;"
          " Delete takes it away and Ctrl+Z brings it back (design of the editor, E7)",
          json.dumps([labels, turned], ensure_ascii=False))
    b.phone(412, 860)
    try:
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{EDGES} === 1")
        middle = b.js(EDGE_MIDDLE)
        point = (middle[0], middle[1] - 12)  # a finger beside the line (review of plan 10, M3)
        b.touch([point], [point], steps=1)
        loaded(b, TOOLBAR)
        sizes = b.js("[...document.querySelectorAll('.edge-toolbar button')].map(e =>"
                     " Math.min(e.getBoundingClientRect().width, e.getBoundingClientRect().height))")
    finally:
        b.desktop(WIDE, HEIGHT)
    check(len(sizes) == 2 and min(sizes) >= 36, "on a phone a tap on a connection shows its toolbar, buttons for a finger",
          json.dumps(sizes))
    b.goto(base + f"/workflows/{flow}")
    errors.fresh(b)


def _a_flow_for_a_runner(db):
    """Rosa may run one workflow, not edit it (review of plan 19, I4)."""
    from sqlalchemy import select

    from flowyard import accounts, projects, workflow_versions, workflows
    from flowyard.models import User, WorkflowMember

    owner = db.scalar(select(User).where(User.email == EMAIL))
    rosa = User(email="rosa@example.com", name="Rosa", instance_role="member",
                password_hash=accounts.hash_password(PASSWORD))
    db.add(rosa)
    db.flush()
    projects.ensure_personal_project(db, rosa)
    made = workflows.create(db, owner, name="Runner's flow")

    def step(node_id, kind, name, params, x):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("m", "manualTrigger", "Start", {}, 0), step("s", "set", "Shape", {"fields": [{"name": "x", "value": "1"}]}, 240),
             step("t", "set", "Then", {"fields": [{"name": "y", "value": "2"}]}, 480)]
    edges = [{"from": "m", "output": "main", "to": "s", "input": "main"}, {"from": "s", "output": "main", "to": "t", "input": "main"}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    db.add(WorkflowMember(workflow_id=made.id, user_id=rosa.id, role="runner", added_by=owner.id))
    return made.id


def a_runner_runs_to_a_step(b):
    """Review of plan 19, I4: a runner's canvas is read-only, yet a click on a step shows the bar with Run to
    this step and Open the step; Tab and Enter show it too."""
    flow_id = _in_the_database(_a_flow_for_a_runner)
    other = _fresh_browser()
    other.goto(base + "/login")
    loaded(other, "!!document.querySelector('input[name=email]')")
    sign_in(other, "rosa@example.com", PASSWORD)
    other.goto(base + f"/workflows/{flow_id}/editor")
    loaded(other, "!!document.querySelector('.editor-canvas [data-step=s]')")
    other.click(".editor-canvas [data-step=s]")
    shown = until(other, "!!document.querySelector('[data-step-run-to]')", timeout=5)
    # an icon since 4. 12. (the owner): its words are its aria-label
    seen = [other.js("document.querySelector('[data-step-edit]')?.getAttribute('aria-label') || ''"),
            other.js("!!document.querySelector('.settings-window')")]
    if shown:
        press(other, "[data-step-run-to]")
    ran = until(other, "document.querySelector('.editor-canvas [data-step=s]')?.dataset.runStatus === 'success'", timeout=15)
    marks = other.js("[...document.querySelectorAll('.editor-canvas [data-step]')].map(e => [e.dataset.step, e.dataset.runStatus || ''])")
    check(bool(shown) and seen[0] in ("Open the step", "Otevřít krok") and seen[1] is False and bool(ran)
          and marks == [["m", "success"], ["s", "success"], ["t", "unreached"]],
          "a runner gets the bar over a clicked step on a read-only canvas and runs to it (review of plan 19)",
          json.dumps([shown, seen, ran, marks], ensure_ascii=False))
    # and in its window, which one who may not edit opens too (plan 99)
    press(other, "[data-step-edit]")
    loaded(other, "!!document.querySelector('.settings-window [data-step-data=s]')")
    press(other, ".settings-window [data-run-here]")
    again = until(other, "document.querySelector('.settings-window [aria-labelledby=settings-output-title]')?.innerText.includes('✓')", timeout=15)
    check(again and other.js("!document.querySelector('.settings-window [data-remove-step]')"), "a runner runs to a step from its window, and may not change it there",
          json.dumps(again))
    other.key("Escape", "Escape", 27)
    until(other, "!document.querySelector('.settings-window')", timeout=5)
    other.key("Escape", "Escape", 27)
    until(other, "!document.querySelector('[data-step-run-to]')", timeout=3)
    other.js("document.querySelector('.editor-canvas .vue-flow__node[data-id=t]').focus()")
    other.key("Enter", "Enter", 13)
    by_keys = until(other, "!!document.querySelector('[data-step-run-to]')", timeout=5)
    check(bool(by_keys), "Tab and Enter on a step show its bar (review of plan 19)", "")
    errors.fresh(other)


def _a_flow_that_names_a_step(db):
    """Start → Order (a total) → Send, an HTTP Request whose body reads Order by its name."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Keeps what is typed")

    def step(node_id, kind, name, params, x):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("m", "manualTrigger", "Start", {}, 0),
             step("o", "set", "Order", {"fields": [{"name": "total", "value": "5"}]}, 240),
             step("h", "httpRequest", "Send", {"method": "POST", "url": "https://example.com/",
                                               "body": {"total": "{{ steps['Order'].json.total }}"}}, 480)]
    edges = [{"from": "m", "output": "main", "to": "o", "input": "main"}, {"from": "o", "output": "main", "to": "h", "input": "main"}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def _draft_of(db, flow):
    from sqlalchemy import select

    from flowyard.models import WorkflowDraft

    found = db.scalars(select(WorkflowDraft).where(WorkflowDraft.workflow_id == flow)).all()
    return [{node["id"]: node for node in one.definition["nodes"]} for one in found]


def the_editor_loses_nothing(b):
    """Audit of 24. 12. 2026: a renamed step is renamed where an expression names it; a JSON text with a mistake stays as
    it was typed; the second window of one person does not write over the first one's draft, and both say so; work that
    cannot be kept any more is said."""
    flow = _in_the_database(_a_flow_that_names_a_step)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    change = ("(() => {{ const f = document.querySelector('.settings-window {}'); f.focus(); f.value = {};"
              " f.dispatchEvent(new Event('input', {{bubbles: true}})); f.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    open_step(b, ".editor-canvas [data-step=o]")
    loaded(b, "!!document.querySelector('.settings-window #settings-name')")
    b.js(change.format("#settings-name", json.dumps("Bill")))
    b.key("Escape", "Escape", 27)
    until(b, "!document.querySelector('.settings-window')", timeout=5)
    open_step(b, ".editor-canvas [data-step=h]")
    loaded(b, "!!document.querySelector('.settings-window [data-param=body] textarea')")
    BODY = "document.querySelector('.settings-window [data-param=body] textarea').value"
    renamed = b.js(BODY)
    check('steps["Bill"].json.total' in json.loads(renamed)["total"] and "Order" not in renamed,
          "a renamed step is renamed in the expressions that name it (audit of 24. 12.)", renamed)
    mistyped = '{"total": 5, "note": "typed for a minute" '
    b.js(change.format("[data-param=body] textarea", json.dumps(mistyped)))
    b.js("document.querySelector('.settings-window #settings-name').focus()")
    said = until(b, "!!document.querySelector('.settings-window [data-param=body] .settings-problem')", timeout=5)
    stays = b.js(BODY)
    b.key("Escape", "Escape", 27)
    until(b, "!document.querySelector('.settings-window')", timeout=5)
    open_step(b, ".editor-canvas [data-step=h]")
    loaded(b, "!!document.querySelector('.settings-window [data-param=body] textarea')")
    check(said and stays == mistyped and b.js(BODY) == mistyped, "a JSON text with a mistake stays as it was typed, also after "
          "the step's window was closed (audit of 24. 12.)", json.dumps([said, stays, b.js(BODY)]))
    b.js(change.format("[data-param=body] textarea", json.dumps('{"total": 6}')))
    b.key("Escape", "Escape", 27)
    kept = False
    for _ in range(40):
        drafts = _in_the_database(lambda db: _draft_of(db, flow))
        kept = bool(drafts) and drafts[0]["h"]["params"]["body"] == {"total": 6} and drafts[0]["o"]["name"] == "Bill"
        if kept:
            break
        time.sleep(0.25)
    # the same person's second window: it starts from the draft; what it changes after the first one went on is not
    # written over it
    other = _fresh_browser()
    other.goto(base + "/login")
    loaded(other, "!!document.querySelector('input[name=email]')")
    sign_in(other, EMAIL, PASSWORD)
    other.goto(base + f"/workflows/{flow}/editor")
    loaded(other, f"{STEPS} === 3")
    for browser, step, name in ((b, "o", "First window"), (other, "h", "Second window")):
        open_step(browser, f".editor-canvas [data-step={step}]")
        loaded(browser, "!!document.querySelector('.settings-window #settings-name')")
        browser.js(change.format("#settings-name", json.dumps(name)))
        browser.key("Escape", "Escape", 27)
        time.sleep(2.5)
    told = until(other, "!!document.querySelector('[data-not-kept] [data-keep-these]')", timeout=10)
    shoot(other, "editor-not-kept")
    names = _in_the_database(lambda db: [{node["name"] for node in one.values()} for one in _draft_of(db, flow)])
    check(kept and told and len(names) == 1 and "First window" in names[0] and "Second window" not in names[0],
          "two windows of one person do not write over each other's work, and the second one says so (audit of 24. 12.)",
          json.dumps([kept, told, [sorted(one) for one in names]]))
    press(other, "[data-keep-these]")
    taken = False
    for _ in range(40):
        names = _in_the_database(lambda db: [{node["name"] for node in one.values()} for one in _draft_of(db, flow)])
        taken = len(names) == 1 and "Second window" in names[0]
        if taken:
            break
        time.sleep(0.25)
    check(taken, "Keep these instead takes the work of the window it is pressed in (audit of 24. 12.)",
          json.dumps([sorted(one) for one in names]))
    # the session ends: the page alone has the work now, and says so
    other.command("Network.clearBrowserCookies")
    open_step(other, ".editor-canvas [data-step=o]")
    loaded(other, "!!document.querySelector('.settings-window #settings-name')")
    other.js(change.format("#settings-name", json.dumps("Signed out")))
    other.key("Escape", "Escape", 27)
    warned = until(other, "!!document.querySelector('[data-not-kept]')", timeout=20)
    check(warned, "work that cannot be kept because the session is over is said (audit of 24. 12.)",
          other.js("(document.querySelector('[data-not-kept]') || {}).textContent"))
    errors.fresh(other)
    errors.fresh(b)


class _EchoServer(Handler):
    """A service a credential is sent to (plan 21): it says what Authorization it got."""
    seen: list[str] = []

    def do_GET(self):  # noqa: N802 - the name http.server calls
        got = self.headers.get("Authorization") or ""
        _EchoServer.seen.append(got)
        self.answer(200, {"authorization": got})


def _a_flow_with_a_credential(db, port, credential_id, name="Echo flow"):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name=name)
    nodes = [{"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
              "credentials": {}, "settings": {}},
             {"id": "h", "name": "Ask the echo", "type": "httpRequest", "type_version": 1, "position": [280, 0],
              "params": {"method": "GET", "url": f"http://127.0.0.1:{port}/who"}, "credentials": {"auth": credential_id},
              "settings": {}}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes,
        "edges": [{"from": "m", "output": "main", "to": "h", "input": "main"}]})
    return made.id


def _referencing(db, workflow_id, store_id, box, fake):
    """A credential of the whole project that references a secret keyed for the project in the fake vault."""
    from sqlalchemy import select

    from flowyard.credentials import service
    from flowyard.models import Project, User, Workflow
    from flowyard.secrets import keys

    owner = db.scalar(select(User).where(User.email == EMAIL))
    project = db.get(Project, db.get(Workflow, workflow_id).project_id)
    fake.put("flowyard/production/shared", {"token": "shared-tok"}, {"flowyard": keys.key_of(db, project)})
    return service.create(db, owner, box, project_id=project.id, name="Shared vault token", type="bearer",
                          production={}, production_hosts="127.0.0.1", uat_uses_production=True, store_id=store_id,
                          references={"production": {"token": "shared#token"}}).id


def _failed_step(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Execution, ExecutionStep

    run = db.scalar(select(Execution.id).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()))
    step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run, ExecutionStep.node_id == "h"))
    return [step.status, (step.error or {}).get("message")] if step is not None else None


class _NtfyServer(Handler):
    """A fake ntfy server for Approval (plan 35): it keeps the messages it gets."""
    messages: list[dict] = []

    def do_POST(self):  # noqa: N802 - the name http.server calls
        _NtfyServer.messages.append(json.loads(self.content() or b"{}"))
        self.answer(200, {"id": "1"})


def _a_flow_to_approve(db, port, who="link", approvers=()):
    """Start → Approve (ntfy to the fake server) → Paid; its credential of the project; internal hosts allowed."""
    from sqlalchemy import select

    from flowyard import instance_settings, workflow_versions, workflows
    from flowyard.credentials import service
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name=f"Approve flow {who}")
    instance_settings.set(db, "runs.http_allowed_hosts", INSIDE)
    phone = service.create(db, owner, _secret_box(), project_id=made.project_id, name=f"Walk ntfy {who}", type="ntfy",
                           production={"server": f"http://127.0.0.1:{port}", "topic": "walk"},
                           production_hosts="127.0.0.1", uat_uses_production=True).id
    nodes = [{"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
              "credentials": {}, "settings": {}},
             {"id": "a", "name": "Approve", "type": "approval", "type_version": 1, "position": [280, 0],
              "params": {"channels": "ntfy", "title": "Pay the invoice?", "text": "Invoice 7", "comment": True,
                         "who": who, "approvers": list(approvers)},
              "credentials": {"ntfy": phone}, "settings": {}},
             {"id": "p", "name": "Paid", "type": "set", "type_version": 1, "position": [560, 0],
              "params": {"fields": [{"name": "paid", "value": "yes"}]}, "credentials": {}, "settings": {}}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes,
        "edges": [{"from": "m", "output": "main", "to": "a", "input": "main"},
                  {"from": "a", "output": "approved", "to": "p", "input": "main"}]})
    return made.id


def an_approval(b):
    """Plan 35: a workflow with Approval run from the editor waits (the status says where, Approve and Reject in
    place); another browser without a session answers through the link with a comment; the run goes on through
    Approved; a signed-in request sends a stranger to sign in; Cancel stops a waiting run."""
    ntfy = ThreadingHTTPServer(("127.0.0.1", 0), _NtfyServer)
    threading.Thread(target=ntfy.serve_forever, daemon=True).start()
    _NtfyServer.messages = []
    try:
        flow = _in_the_database(lambda db: _a_flow_to_approve(db, ntfy.server_address[1]))
        b.viewport(WIDE, HEIGHT)
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 3")
        open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(2)")
        loaded(b, "!!document.querySelector('.settings-window [data-credential-slot]')")
        slots = b.js("[...document.querySelectorAll('.settings-window [data-credential-slot]')]"
                     ".filter((slot) => slot.offsetParent).map((slot) => slot.dataset.credentialSlot)")
        check(slots == ["ntfy"], "Approval shows only the credential of the channel ticked (the owner, 4. 12.)",
              json.dumps(slots))
        b.key("Escape", "Escape", 27)
        press(b, "[data-run-button]")
        loaded(b, "!!document.querySelector('[data-approval-answer]')")
        said = b.js("document.querySelector('.editor-status').textContent")
        shoot(b, "approval-editor")
        link = next((word for message in _NtfyServer.messages for word in message.get("message", "").split()
                     if "/approval/" in word), "")
        check("Approve" in said and link.startswith(base + "/approval/"),
              "a run with Approval waits: the status names the step, the editor offers Approve and Reject, the ntfy "
              "message carries the link (plan 35)", json.dumps([said, link]))
        other = _fresh_browser()
        other.goto(link)
        loaded(other, "!!document.querySelector('[data-approval]')")
        shoot(other, "approval-page")
        fill(other, "#approval-comment", "Fine by me")
        press(other, "button[value=approved]")
        loaded(other, "!!document.querySelector('[data-said]')")
        shoot(other, "approval-thanks")
        loaded(b, "!document.querySelector('[data-approval-answer]')")
        ended = _in_the_database(lambda db: _approval_run_of(db, flow))
        check(ended == ["success", "Fine by me"], "an answer through the link without a session sends the run on "
              "through Approved with its comment (plan 35)", json.dumps(ended))
        guarded = _in_the_database(lambda db: _a_flow_to_approve(db, ntfy.server_address[1], "signed_in",
                                                                  ["user-1"]))
        b.goto(base + f"/workflows/{guarded}/editor")
        loaded(b, f"{STEPS} === 3")
        _NtfyServer.messages = []
        press(b, "[data-run-button]")
        loaded(b, "!!document.querySelector('[data-approval-answer]')")
        link = next((word for message in _NtfyServer.messages for word in message.get("message", "").split()
                     if "/approval/" in word), "")
        stranger = _fresh_browser()
        stranger.goto(link)
        check(stranger.js("location.pathname") == "/login", "a request for signed-in people sends a stranger to sign "
              "in first, never showing its text (plan 35)", stranger.js("location.href"))
        run_id = _in_the_database(lambda db: _waiting_run_of(db, guarded))
        canceled = b.js(f"fetch('/api/v1/runs/{run_id}/cancel', {{method: 'POST', headers: {{'X-Flowyard': '1', "
                        "'Content-Type': 'application/json'}, body: '{}'}).then(r => r.json()).then(r => r.status)")
        check(canceled == "canceled", "Cancel stops a run that waits for an answer (plan 35)", str(canceled))
    finally:
        ntfy.shutdown()
        ntfy.server_close()


def _approval_run_of(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Approval, Execution

    run = db.scalar(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()).limit(1))
    request = db.scalar(select(Approval).where(Approval.execution_id == run.id))
    return [run.status, request.comment if request else None]


def _waiting_run_of(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Execution

    return db.scalar(select(Execution.id).where(Execution.workflow_id == workflow_id, Execution.status == "waiting"))


def _personal_project_of_the_owner(db):
    from sqlalchemy import select

    from flowyard.models import Project, User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    return db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == owner.id))


def _a_flow_with_variables(db):
    """Start → Write count (5) → Read count, in the owner's personal project."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Variables flow")

    def step(node_id, kind, name, params, x):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("m", "manualTrigger", "Start", {}, 0),
             step("w", "writeVariable", "Write count", {"name": "count", "value": "5", "type": "number"}, 280),
             step("r", "readVariables", "Read count", {"names": ["count"]}, 560)]
    edges = [{"from": "m", "output": "main", "to": "w", "input": "main"},
             {"from": "w", "output": "main", "to": "r", "input": "main"}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def _variable_of(db, name, environment):
    from flowyard import variables

    return variables.read(db, _personal_project_of_the_owner(db), [name], environment)


def project_variables_and_chat_starts(b):
    """Plan 36: the dialog Variables makes a variable and lists it with its origin; a run from the editor writes one
    (UAT only) and reads it; the step windows of Telegram message and Discord message (their messages come from the
    services themselves: the unit tests read them from fake servers)."""
    project = _in_the_database(_personal_project_of_the_owner)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/projects/{project}")
    loaded(b, "!!document.querySelector('[data-dialog=variables]')")
    press(b, ".page-actions [data-dialog=variables]")
    modal(b, "variables")
    b.click("#variables .variable-new > summary")
    fill(b, "#field-variable_name-new", "region")
    fill(b, "#field-variable_production-new", "eu")
    fill(b, "#field-variable_comment-new", "Where invoices go")
    shoot(b, "variables-new")
    press(b, "#variables .variable-new button[type=submit]")
    loaded(b, "!!document.querySelector('#variables [data-variable]')")
    row = b.js("document.querySelector('#variables [data-variable]').textContent")
    check("region" in row and "eu" in row and "Where invoices go" in row,
          "the dialog Variables makes a variable and lists it with its value and comment (plan 36)", row[:200])
    press(b, "#variables [data-variable] a[data-list-link=variable]")
    drawn = until(b, "location.search.includes('variable=') && !!document.querySelector('#variables[open] [data-variable] form')",
                  timeout=10)
    b.goto(base + f"/projects/{project}#variables")
    modal(b, "variables")
    press(b, "#variables [data-dialog^='variable-']")
    asked = until(b, "!!document.querySelector('dialog[id^=variable-][open] .btn.danger')", timeout=5)
    b.key("Escape", "Escape", 27)
    kept = until(b, "!!document.querySelector('#variables [data-variable]')", timeout=5)
    check(drawn and asked and kept, "a variable's form comes when Edit is pressed, and Delete asks first (audit of 24. 12.)",
          json.dumps([drawn, asked, kept]))
    flow = _in_the_database(_a_flow_with_variables)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    press(b, "[data-run-button]")
    loaded(b, "(document.querySelector('.editor-status')?.textContent || '').length > 0")
    until(b, "/done|hotov/i.test(document.querySelector('.editor-status').textContent)", timeout=30)
    written = _in_the_database(lambda db: [_variable_of(db, "count", "uat"), _variable_of(db, "count", "production")])
    check(written == [{"count": 5}, {"count": None}], "a run of the editor writes a variable in UAT only and reads it "
          "(plan 36)", json.dumps(written))
    press(b, "[data-add-step]")
    loaded(b, "!!document.querySelector('[data-step-type=telegramTrigger]') "
              "&& !!document.querySelector('[data-step-type=discordTrigger]')")
    check(True, "Steps offers Telegram message and Discord message (plan 36)")
    b.key("Escape", "Escape", 27)


def _a_flow_with_code_and_akamai(db):
    """Start → Code (doubles) and an Akamai step of its own (not connected: its window is looked at only)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Code flow")

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("m", "manualTrigger", "Start", {}, 0),
             step("c", "code", "Double", {"mode": "all", "code": "return [{doubled: items.length * 2}];"}, 280),
             step("k", "akamai", "Purge", {"action": "purge", "objects": "https://example.com/"}, 280, 220)]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes,
        "edges": [{"from": "m", "output": "main", "to": "c", "input": "main"}]})
    return made.id


def _last_run_output(db, workflow_id, node_id):
    from sqlalchemy import select

    from flowyard.models import Execution, ExecutionStep

    run = db.scalar(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()).limit(1))
    step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run.id, ExecutionStep.node_id == node_id))
    return [run.status, step.outputs if step else None]


def akamai_and_code(b):
    """Plan 37: a Code step run from the editor gives what its JavaScript returned; Akamai's window shows the fields
    of the action chosen."""
    flow = _in_the_database(_a_flow_with_code_and_akamai)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    press(b, "[data-run-button]")
    until(b, "/done|hotov/i.test(document.querySelector('.editor-status')?.textContent || '')", timeout=30)
    ran = _in_the_database(lambda db: _last_run_output(db, flow, "c"))
    check(ran == ["success", {"main": [{"json": {"doubled": 2}}]}],
          "a Code step's JavaScript runs from the editor and gives its items (plan 37)", json.dumps(ran))
    open_step(b, ".editor-canvas .vue-flow__node[data-id=k]")
    loaded(b, "!!document.querySelector('.settings-window #param-objects')")
    shown = b.js("(() => { const seen = (s) => !!document.querySelector(s)?.offsetParent;"
                 " return {objects: seen('#param-objects'), path: seen('#param-path')}; })()")
    shoot(b, "akamai-window")
    check(shown == {"objects": True, "path": False},
          "Akamai's window shows Fast Purge's fields and hides an API call's (plan 37)", json.dumps(shown))
    b.key("Escape", "Escape", 27)


def _a_flow_to_pack(db):
    """Start → Add x → Add y → Last, in UAT."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Package flow")

    def step(node_id, name, params, x):
        return {"id": node_id, "name": name, "type": "set" if node_id != "m" else "manualTrigger", "type_version": 1,
                "position": [x, 0], "params": params, "credentials": {}, "settings": {}}

    def setting(name, value):
        return {"fields": [{"name": name, "value": value}]}

    nodes = [step("m", "Start", {}, 0), step("a", "Add x", setting("x", "1"), 260), step("b", "Add y", setting("y", "2"), 520),
             step("c", "Last", setting("z", "3"), 780)]
    edges = [{"from": one, "output": "main", "to": two, "input": "main"} for one, two in (("m", "a"), ("a", "b"), ("b", "c"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def step_packages(b):
    """Plan 38: two steps chosen and packed (a frame with its ends, a Run package in their place); a run gives what it
    gave before; the frame folds and unfolds; Unpack puts the steps back."""
    flow = _in_the_database(_a_flow_to_pack)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 4")
    b.click(".editor-canvas [data-step=a]")
    b.command("Input.dispatchKeyEvent", type="rawKeyDown", key="Control", code="ControlLeft", windowsVirtualKeyCode=17,
              nativeVirtualKeyCode=17, modifiers=2)
    b.click(".editor-canvas [data-step=b]")
    b.command("Input.dispatchKeyEvent", type="keyUp", key="Control", code="ControlLeft", windowsVirtualKeyCode=17,
              nativeVirtualKeyCode=17)
    loaded(b, "!!document.querySelector('[data-selection-pack]')")
    press(b, "[data-selection-pack]")
    loaded(b, "!!document.querySelector('[data-package-frame]')")
    packed = b.js("({frames: document.querySelectorAll('[data-package-frame]').length,"
                  " steps: document.querySelectorAll('.editor-canvas .vue-flow__node-step').length})")
    shoot(b, "package-packed")
    check(packed == {"frames": 1, "steps": 7}, "Pack makes a frame of two steps with its ends and a Run package in "
          "their place (plan 38)", json.dumps(packed))
    press(b, "[data-run-button]")
    until(b, "/done|hotov/i.test(document.querySelector('.editor-status')?.textContent || '')", timeout=30)
    ran = _in_the_database(lambda db: _last_run_output(db, flow, "c"))
    check(ran[0] == "success" and ran[1]["main"][0]["json"] == {"x": "1", "y": "2", "z": "3"},
          "a run through the package gives what the steps gave before (plan 38)", json.dumps(ran))
    named = []
    for text, key in (("Prices", ("Enter", "Enter", 13)), ("Never mind", ("Escape", "Escape", 27))):
        press(b, "[data-package-rename]")
        until(b, "document.activeElement?.matches('.package-name-field')", timeout=5)
        b.type_text(text)
        b.key(*key)
        until(b, "!!document.querySelector('[data-package-rename]')", timeout=5)
        named.append(b.js("document.querySelector('[data-package-rename]')?.textContent"))
    # both take the field away while the browser still says what was typed into it: an error on the console, once
    check(named == ["Prices", "Prices"], "Enter keeps a package's new name, Escape the one it had", json.dumps(named))
    lines = "document.querySelectorAll('.editor-canvas .vue-flow__edge path.vue-flow__edge-path').length"
    lines_before = steady(b, lines)
    press(b, "[data-package-fold]")
    folded = until(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step:not([style*=\"display: none\"])')"
                      ".length === 3 || !!document.querySelector('.package-folded')", timeout=5)
    press(b, "[data-package-fold]")
    unfolded = until(b, "!document.querySelector('.package-folded')", timeout=5) \
        and steady(b, lines) == lines_before  # its connections drawn again (the owner, 7. 12.)
    press(b, "[data-package-unpack]")
    back = until(b, f"{STEPS} === 4 && !document.querySelector('[data-package-frame]')", timeout=5)
    check(folded and unfolded and back, "a package's frame folds and unfolds, and Unpack puts its steps back (plan 38)",
          json.dumps([folded, unfolded, back]))


def _a_flow_with_a_package(db):
    """Start → Run package → Last, and the package: Package input → Add y → a step with a long name → Package output."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Packed orders")

    def step(node_id, name, x, y=0, kind="set", package=None):
        one = {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y],
               "params": {"fields": [{"name": node_id, "value": "1"}]} if kind == "set" else {}, "credentials": {},
               "settings": {}}
        if package:
            one["package"] = package
        return one

    nodes = [step("m", "Start", 0, kind="manualTrigger"), step("r", "Run package", 260, kind="runPackage"),
             step("c", "Last", 520), step("pi", "Package input", 0, 220, "packageInput", "p1"),
             step("a", "Add y", 260, 220, package="p1"),
             step("b", "Fetch the orders of the e-shop and the warehouse", 520, 220, package="p1"),
             step("po", "Package output", 780, 700, "packageOutput", "p1")]  # a frame with room left empty
    nodes[1]["params"] = {"package": "p1"}
    edges = [{"from": one, "output": "main", "to": two, "input": "main"}
             for one, two in (("m", "r"), ("r", "c"), ("pi", "a"), ("a", "b"), ("b", "po"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges,
        "packages": [{"id": "p1", "name": "Orders"}],
        # a note stuck to a step of the package: it goes along when the frame is dragged (the owner, 8. 12.)
        "notes": [{"id": "n1", "text": "Mind the stock", "step": "a", "side": "bottom"}]})
    return made.id


FRAME_HOLDS = ("(() => { const f = document.querySelector('[data-package-frame]').getBoundingClientRect();"
               " return [...document.querySelectorAll('.editor-canvas .vue-flow__node-step')]"
               ".map((n) => n.getBoundingClientRect()).filter((r) => r.top > f.top && r.top < f.bottom)"
               ".every((r) => r.right <= f.right && r.bottom <= f.bottom); })()")
FRAME_AT = "document.querySelector('.vue-flow__node-package').style.transform"
PANE_AT = "document.querySelector('.vue-flow__viewport, .vue-flow__transformationpane').style.transform"


def a_package_chosen_with_steps_outside_it(b):
    """The owner, 7. 12.: a box around a package and the steps above it chooses the package whole (its frame marked,
    Pack not offered); a drag of a chosen step moves the frame with them as the mouse goes, and it stays where it was
    let go (it jumped there only when they were let go)."""
    flow = _in_the_database(_a_flow_with_a_package)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 7")
    _settled(b, PANE_AT)
    b.middle_drag((40, 500), (40, 650))  # the steps above the package off the editor's bar
    _settled(b, PANE_AT)
    frame = b.js("(() => { const r = document.querySelector('.vue-flow__node-package').getBoundingClientRect();"
                 " return [r.left, r.top, r.right, r.bottom]; })()")
    b.drag((frame[0] - 30, frame[1] - 160), (frame[2] + 20, frame[3] + 20))
    chosen = until(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step.selected').length === 7"
                      " && !!document.querySelector('.package-chosen') && !!document.querySelector('[data-selection-bar]')"
                      " && !document.querySelector('[data-selection-pack]')", timeout=5)
    start = b.centre(".editor-canvas .vue-flow__node[data-id=m]")
    before = b.js(FRAME_AT)
    b.mouse("mouseMoved", *start)
    b.mouse("mousePressed", *start, buttons=1)
    for i in range(1, 11):
        b.mouse("mouseMoved", start[0] + 8 * i, start[1] + 5 * i, buttons=1)
        time.sleep(0.02)
    time.sleep(0.15)
    during = b.js(FRAME_AT)
    b.mouse("mouseReleased", start[0] + 80, start[1] + 50, buttons=0)
    time.sleep(0.6)
    after = b.js(FRAME_AT)
    def at(text):
        return [float(one) for one in re.findall(r"-?[0-9.]+", text or "")[:2]]

    same = len(at(after)) == 2 and len(at(during)) == 2 and all(abs(x - y) < 1.5 for x, y in zip(at(after), at(during)))
    check(chosen and during != before and same, "a package chosen with the steps outside it is marked whole, "
          "and its frame goes with them as they are dragged, staying where it was let go (the owner, 7. 12.)",
          json.dumps([chosen, before, during, after]))
    drawn = b.js(STEPS)  # the steps and the frame
    b.js("document.querySelector('.editor-canvas .vue-flow__node.selected').dispatchEvent(new ClipboardEvent('cut',"
         " {clipboardData: new DataTransfer(), bubbles: true}))")
    cut = until(b, f"{STEPS} === 0 && !document.querySelector('.vue-flow__node-package')", timeout=5)
    b.key("z", "KeyZ", 90, modifiers=2)
    check(cut and until(b, f"{STEPS} === {drawn}", timeout=5),
          "Ctrl+X takes a package chosen whole with its frame, as Delete does, and one undo brings it back (audit of 24. 12.)",
          json.dumps([cut, b.js(STEPS)]))


def a_draft_comes_back_and_a_save_is_named(b):
    """The owner, 7. 12.: a workflow left unsaved keeps its changes as a draft and shows them again, with Discard; a
    save asks for the version's name and notes (what changed), and the versions tell first what runs in production and
    in UAT, their rows marked."""
    flow = _in_the_database(_a_flow_with_a_package)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 7")
    _settled(b, PANE_AT)
    open_step(b, ".editor-canvas [data-step=c]")
    loaded(b, "!!document.querySelector('.settings-window #settings-name')")
    b.js("(() => { const e = document.querySelector('#settings-name'); e.value = 'Last of all';"
         " e.dispatchEvent(new Event('change')); })()")
    b.key("Escape", "Escape", 27)
    time.sleep(2)  # kept as a draft a moment after the change
    b.goto(base + f"/workflows/{flow}/editor")
    back = until(b, "!!document.querySelector('[data-draft-back]')"
                    " && document.querySelector('.editor-canvas [data-step=c]')?.textContent.includes('Last of all')", timeout=10)
    look(b, "a draft brought back in the editor", "editor-draft-back", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-save-menu]")
    press(b, "[data-save=uat]")
    loaded(b, "!!document.querySelector('[data-save-dialog][open]')")
    until(b, "document.querySelector('[data-save-note]').value !== ''")  # they come once the version there was read
    offered = b.js("[document.querySelector('[data-save-title]').value, document.querySelector('[data-save-note]').value]")
    look(b, "a save asks for the version's name and notes", "editor-save-dialog", b.js("document.documentElement.dataset.theme"),
         WIDE)
    b.js("(() => { const e = document.querySelector('[data-save-title]'); e.value = 'Renamed the last step';"
         " e.dispatchEvent(new Event('input')); })()")
    press(b, "[data-save-confirm]")
    saved = until(b, "!document.querySelector('[data-draft-back]') && !document.querySelector('[data-save-dialog][open]')",
                  timeout=10)
    press(b, "[data-versions-open]")
    shown = until(b, "document.querySelector('[data-deployed=uat]')?.textContent.includes('Renamed the last step')"
                     " && !!document.querySelector('.version-row.is-uat [data-version-badge=uat]')", timeout=10)
    look(b, "the versions, what runs where first", "editor-versions", b.js("document.documentElement.dataset.theme"), WIDE)
    b.goto(base + f"/workflows/{flow}/editor")
    gone = until(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 7", timeout=10) \
        and not b.js("!!document.querySelector('[data-draft-back]')")
    check(back and offered[1].startswith(("Změněno", "Changed")) and saved and shown and gone,
          "a workflow left unsaved comes back as it was; a save asks for the version's name and notes (what changed); "
          "the versions tell what runs where first (the owner, 7. 12.)", json.dumps([back, offered, saved, shown, gone],
                                                                                    ensure_ascii=False))


def _a_flow_with_somebody_s_credential(db):
    """A workflow of the owner's a colleague edits too; its last version is hers, with a credential of her own."""
    from sqlalchemy import select

    from flowyard import projects, workflow_members, workflow_versions, workflows
    from flowyard.credentials import service
    from flowyard.models import User
    from tests._engine import definition, edge, node
    from tests._world import add_user

    owner, carol = db.scalar(select(User).where(User.email == EMAIL)), add_user(db, "Carol Colleague")
    made = workflows.create(db, owner, name="Called with hers")
    workflow_members.add(db, owner, made.id, user_id=carol.id, role="editor")
    hers = service.create(db, carol, _secret_box(), name="Carol's bank", type="bearer",
                          project_id=projects.ensure_personal_project(db, carol).id, production={"token": "x"},
                          production_hosts="api.example.com").id
    call = node("c", "httpRequest", "Call the bank", {"url": "https://api.example.com"}, x=280)
    workflow_versions.save(db, carol, made.id, target="uat", base_version=1, definition=definition(
        [node("m", "manualTrigger", "Start"), {**call, "credentials": {"auth": hers}}], [edge("m", "c")]))
    return made.id


def _newest_version(db, flow):
    """[its number, who saved it, the credentials of its last step, its notes]."""
    from sqlalchemy import select

    from flowyard.models import User, WorkflowVersion, WorkflowVersionNote

    row = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == flow).order_by(WorkflowVersion.number.desc()).limit(1))
    note = db.get(WorkflowVersionNote, row.id)
    return [row.number, db.get(User, row.saved_by).email, row.definition["nodes"][-1]["credentials"], note.note if note else None]


def a_save_without_somebody_s_credential(b):
    """Plan 87 (the owner, 26. 12.): saving a workflow with a credential one may not use asks whether to save without it.
    Cancel saves nothing and marks the step; Take off and save takes it off, saves and says so in the version's notes."""
    flow = _in_the_database(_a_flow_with_somebody_s_credential)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 2")
    _settled(b, PANE_AT)
    open_step(b, ".editor-canvas [data-step=m]")
    loaded(b, "!!document.querySelector('.settings-window #settings-name')")
    b.js("(() => { const e = document.querySelector('#settings-name'); e.value = 'Begin'; e.dispatchEvent(new Event('change')); })()")
    b.key("Escape", "Escape", 27)
    asked = "!!document.querySelector('[data-without-credentials][open]')"
    save_to(b, "uat")
    first = until(b, asked, timeout=10)
    said = b.js("document.querySelector('.without-list').innerText")
    focused = b.js("document.activeElement.textContent.trim()")
    look(b, "a save asks whether to go on without a credential", "editor-without-credentials",
         b.js("document.documentElement.dataset.theme"), WIDE)
    b.key("Escape", "Escape", 27)
    closed = until(b, f"!({asked})")
    kept = _in_the_database(lambda db: _newest_version(db, flow))
    marked = b.js("[!!document.querySelector('.editor-canvas [data-step=c] .step-warn'), document.activeElement.hasAttribute('data-save-menu')]")
    check(first and "Call the bank" in said and "Carol's bank" in said and focused in ("Zrušit", "Cancel") and closed
          and kept[0] == 2 and kept[2] != {} and marked == [True, True],
          "a save with a credential one may not use asks first, naming the step and it; Cancel saves nothing (plan 87)",
          json.dumps([first, said, focused, closed, kept, marked], ensure_ascii=False))
    save_to(b, "uat")
    second = until(b, asked, timeout=10)
    press(b, "[data-without-save]")
    saved = until(b, f"!({asked}) && !document.querySelector('[data-save-menu]').disabled", timeout=10)
    time.sleep(1)
    now = _in_the_database(lambda db: _newest_version(db, flow))
    check(second and saved and now[0] == 3 and now[1] == EMAIL and now[2] == {} and "Call the bank" in (now[3] or "").split("\n")[-1],
          "Take off and save saves the steps without it, and the version's notes say which", json.dumps([second, saved, now], ensure_ascii=False))
    check(b.js("document.activeElement.hasAttribute('data-save-menu')"), "the focus is back on Save", b.js("document.activeElement.outerHTML.slice(0, 200)"))


def back_and_forward_in_a_step_s_window(b):
    """The owner, 7. 12.: a step's window has buttons on its sides to the step before and after it in the flow (Alt
    with an arrow too), and its data panels do not glow."""
    flow = _in_the_database(_a_flow_with_a_package)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 7")
    _settled(b, PANE_AT)
    open_step(b, ".editor-canvas [data-step=a]")
    loaded(b, "document.querySelector('.settings-window')?.dataset.settingsStep === 'a'")
    sides = b.js("[...document.querySelectorAll('[data-step-nav]')].map((one) => one.dataset.stepNav).join(',')")
    look(b, "a step's window with the steps before and after it", "step-window-sides",
         b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-step-nav=after]")
    forward = until(b, "document.querySelector('.settings-window')?.dataset.settingsStep === 'b'", timeout=5)
    b.key("ArrowLeft", "ArrowLeft", 37, modifiers=1)  # Alt
    back = until(b, "document.querySelector('.settings-window')?.dataset.settingsStep === 'a'", timeout=5)
    plain = b.js("[...document.querySelectorAll('.settings-window .step-data')]"
                 ".every((one) => getComputedStyle(one).boxShadow === 'none')")
    b.key("Escape", "Escape", 27)
    check(sides == "before,after" and forward and back and plain, "a step's window goes to the step before or after "
          "it, by its side buttons or Alt and an arrow; its data panels do not glow (the owner, 7. 12.)",
          json.dumps([sides, forward, back, plain]))


def packages_on_a_phone(b):
    """The owner, 7. 12.: a package's frame holds a step with a long name; ? says what a package is; on a phone a finger
    beside a step's dot inside the frame starts a connection, and a drag on the frame's empty part moves the canvas,
    never the package (the frame is moved by its head)."""
    flow = _in_the_database(_a_flow_with_a_package)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node-step').length === 7"
              " && !!document.querySelector('[data-package-frame]')")
    holds = until(b, FRAME_HOLDS, timeout=5)
    _settled(b, PANE_AT)  # the first fit done
    head = b.js("(() => { const r = document.querySelector('.package-count').getBoundingClientRect();"
                " return [r.right + 30, r.top + r.height / 2]; })()")
    under = b.js("(() => { const e = document.elementFromPoint(%f, %f); return (e ? e.className : 'none') + ' / '"
                 " + document.querySelectorAll('dialog[open]').length; })()" % tuple(head))
    before = b.js(FRAME_AT)
    step_at = "document.querySelector('.vue-flow__node[data-id=a]').style.transform"
    step_before = b.js(step_at)
    b.mouse("mouseMoved", *head)
    b.mouse("mousePressed", *head, buttons=1)
    for i in range(1, 11):
        b.mouse("mouseMoved", head[0] + 6 * i, head[1] + 4 * i, buttons=1)
        time.sleep(0.02)
    time.sleep(0.15)  # the canvas draws the move
    step_during, frame_during = b.js(step_at), b.js(FRAME_AT)  # the frame's steps go with it as it moves
    # the note stuck to a step of it too, under the step as it goes (the owner, 8. 12.: it jumped once let go)
    note_under = b.js("(() => { const s = document.querySelector('.vue-flow__node[data-id=a]').getBoundingClientRect();"
                      " const n = document.querySelector('.vue-flow__node-note').getBoundingClientRect();"
                      " return Math.abs(n.left - s.left) < 2 && n.top > s.bottom && n.top - s.bottom < 30; })()")
    b.mouse("mouseReleased", head[0] + 60, head[1] + 40, buttons=0)
    by_head = until(b, f"{FRAME_AT} !== {json.dumps(before)}", timeout=5) and step_during != step_before and note_under
    frame_after = b.js(FRAME_AT)
    b.key("z", "KeyZ", 90, modifiers=2)
    # a step of the package (its input) dragged twice: the second move goes with the mouse too (the owner, 7. 12.)
    input_at = "document.querySelector('.vue-flow__node[data-id=pi]').style.transform"
    steps_follow = []
    for _ in range(2):
        start = b.centre(".editor-canvas .vue-flow__node[data-id=pi]")
        was = b.js(input_at)
        b.mouse("mouseMoved", *start)
        b.mouse("mousePressed", *start, buttons=1)
        for i in range(1, 9):
            b.mouse("mouseMoved", start[0] + 5 * i, start[1] + 3 * i, buttons=1)
            time.sleep(0.02)
        # while it is held (a busy machine draws later than a fixed wait)
        steps_follow.append(until(b, f"{input_at} !== {json.dumps(was)}", timeout=3))
        b.mouse("mouseReleased", start[0] + 40, start[1] + 24, buttons=0)
        time.sleep(0.4)
    moved_by_head = by_head
    by_head = by_head and all(steps_follow)
    press(b, "[data-package-help]")
    helped = until(b, "document.querySelector('[data-package-help-text]')?.open === true", timeout=5)
    look(b, "What is a package?", "package-help", b.js("document.documentElement.dataset.theme"), WIDE)
    b.key("Escape", "Escape", 27)
    until(b, "!document.querySelector('dialog[open]')", timeout=5)
    # a step added from the output of a step of the package belongs to it
    dot = b.js("(() => { const r = document.querySelector('.vue-flow__node[data-id=a] .vue-flow__handle.source')"
               ".getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    b.drag(tuple(dot), (dot[0] + 40, dot[1] + 140))
    loaded(b, "!!document.querySelector('.store')")
    press(b, store_step(b, "set"))
    joined = until(b, "parseInt(document.querySelector('.package-count')?.textContent || '0', 10) === 5"
                      " && !document.querySelector('.step-unfinished [data-missing]')?.textContent.includes('package')",
                   timeout=5)
    b.key("Escape", "Escape", 27)  # the new step's window
    time.sleep(0.3)
    b.key("z", "KeyZ", 90, modifiers=2)  # the step taken back: the editor as it was saved
    check(holds and helped and by_head and joined, "a package's frame holds a step with a long name, ? says what a "
          "package is, its head moves it with its steps, a step added from one of them belongs to it (the owner, 7. 12.)",
          json.dumps([holds, helped, by_head, joined, before, frame_during, step_before, step_during, head, under,
                      moved_by_head, frame_after, steps_follow]))
    b.phone(400, 800)
    try:
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, "!!document.querySelector('[data-package-frame]')")
        time.sleep(1)  # fitted
        dot = b.js("(() => { const r = document.querySelector('.vue-flow__node[data-id=a] .vue-flow__handle.source')"
                   ".getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        frame = b.js(FRAME_AT)
        x, y = dot[0] + 5, dot[1] + 6  # a finger beside the dot, not on it
        b.command("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y, "id": 0}])
        for i in range(1, 13):
            b.command("Input.dispatchTouchEvent", type="touchMove",
                      touchPoints=[{"x": x + 3 * i, "y": y + 12 * i, "id": 0}])
            time.sleep(0.02)
        line = b.js("!!document.querySelector('.vue-flow__connection path, .vue-flow__connectionline')")
        b.command("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        time.sleep(0.4)
        b.js("document.querySelector('.store .store-head button')?.click()")  # Steps opened for the connection
        until(b, "!document.querySelector('.store')", timeout=5)
        kept = b.js(FRAME_AT) == frame
        # the frame's empty lower left, far from its head and its steps (a finger near the head takes the head: the
        # browser moves a touch to what can be touched nearby)
        body = b.js("(() => { const r = document.querySelector('[data-package-frame]').getBoundingClientRect();"
                    " return [r.left + r.width * 0.2, r.bottom - r.height * 0.25]; })()")
        pane = b.js(PANE_AT)
        under = b.js("(() => { const e = document.elementFromPoint(%f, %f); return e ? e.className : null; })()" % tuple(body))
        b.touch([tuple(body)], [(body[0] + 40, body[1] - 60)])
        time.sleep(0.4)
        moved = [pane, b.js(PANE_AT), frame, b.js(FRAME_AT), under, body]
        panned = moved[1] != moved[0] and moved[3] == moved[2]
    finally:
        b.desktop(WIDE, HEIGHT)
    check(line and kept and panned, "on a phone a finger beside a step's dot in a package starts a connection, and a "
          "drag on the frame's empty part moves the canvas, never the package (the owner, 7. 12.)",
          json.dumps([line, kept, panned, moved]))


def _a_flow_with_vars_and_console(db):
    """Start → Set ({{ vars.region }} and {{ json }} marked) → Code (console.log), in UAT; the project's variable."""
    from sqlalchemy import select

    from flowyard import variables, workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Night flow")
    variables.create(db, owner, made.project_id, name="night_region", type="text", production="eu", uat="test-eu",
                     uat_same=False, comment="The walk-through's")
    nodes = [{"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
              "credentials": {}, "settings": {}},
             {"id": "s", "name": "Mark", "type": "set", "type_version": 1, "position": [260, 0],
              "params": {"fields": [{"name": "where", "value": "{{ vars.night_region }}/{{ execution.environment }}"}]},
              "credentials": {}, "settings": {}},
             {"id": "c", "name": "Tell", "type": "code", "type_version": 1, "position": [520, 0],
              "params": {"mode": "all", "code": 'console.log("seen", items.length, vars.night_region);\nreturn items;'},
              "credentials": {}, "settings": {}}]
    edges = [{"from": one, "output": "main", "to": two, "input": "main"} for one, two in (("m", "s"), ("s", "c"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


NO_JAVASCRIPT = {  # step: (its field, what people write there)
    "ssh": ("command", "sudo systemctl status nginx | grep {{ json.name | shell_quote }}"),
    "postgres": ("query", "SELECT id, name\nFROM orders WHERE country = %s LIMIT {{ json.count }}"),
    "mysql": ("query", "SELECT `id` FROM `orders` LIMIT {{ json.count }}"),
    "graphql": ("query", "query Orders {\n  orders(first: {{ json.count }}) { id }\n}"),
    "sendEmail": ("html", "<p>The order {{ json.id }} is on its way.</p>")}


def _a_flow_with_other_languages(db):
    """Start → one step after another whose field holds a command, a query or a page."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User
    from flowyard.nodes import REGISTRY

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Other languages")
    nodes = [{"id": kind, "name": f"The step {kind}", "type": kind, "type_version": REGISTRY[kind].type_version,
              "position": [260 * at, 0], "params": params, "credentials": {}, "settings": {}}
             for at, (kind, params) in enumerate([("manualTrigger", {}), *(
                 (kind, {field: written}) for kind, (field, written) in NO_JAVASCRIPT.items())])]
    edges = [{"from": one["id"], "output": "main", "to": two["id"], "input": "main"} for one, two in zip(nodes, nodes[1:])]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def only_the_code_step_is_javascript(b):
    """A command of SSH, a query and a page were checked as JavaScript: "expecting ';'" stood under each (the owner, 27. 12.)."""
    flow = _in_the_database(_a_flow_with_other_languages)
    b.viewport(WIDE, HEIGHT)
    for kind, (field, written) in NO_JAVASCRIPT.items():
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === {len(NO_JAVASCRIPT) + 1}")
        open_step(b, f".editor-canvas [data-step={kind}]")
        loaded(b, f"!!document.getElementById('param-{field}')")
        b.js(f"(() => {{ const f = document.getElementById('param-{field}'); f.value += ' '; "
             "f.dispatchEvent(new Event('input', {bubbles: true})); })()")
        time.sleep(1.5)  # the check of JavaScript asks half a second after the last key
        found = b.js(f"(() => {{ const f = document.getElementById('param-{field}'); return [f.value.trimEnd(),"
                     " document.querySelector('.settings-window [data-code-marks]')?.textContent || '',"
                     " f.getAttribute('aria-invalid') === 'true', f.classList.contains('code'), f.spellcheck,"
                     " [...f.parentElement.querySelectorAll('[data-expr-mirror] .expr-part')].map((one) => one.textContent),"
                     " performance.getEntriesByType('resource').some((one) => one.name.endsWith('/code/check'))]; })()")
        beside = b.js("[...document.querySelectorAll('.settings-window .expr-field')].map((one) => [one.getBoundingClientRect(),"
                      " one.querySelector('input, textarea').getBoundingClientRect()]).filter(([back, field]) => back.width"
                      " && ['top', 'right', 'bottom', 'left'].some((side) => Math.abs(back[side] - field[side]) > 0.5))"
                      ".map(([back, field]) => back.bottom - field.bottom)")
        check(beside == [], f"{kind}: the dark ground of a field ends where its frame does (the owner, 27. 12.)", json.dumps(beside))
        check(found == [written, "", False, True, False, [written[written.index("{{"):written.index("}}") + 2]], False],
              f"{kind}: what is no JavaScript is not checked as JavaScript, and its {{{{ }}}} are in colour as in every field",
              json.dumps(found, ensure_ascii=False))
        shoot(b, f"no-javascript-{kind}")


def a_bot_s_token_says_where_its_chat_goes(b):
    """The token is all of a Telegram bot; where the chat's number goes, the page did not say (the owner, 27. 12.)."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/credentials")
    loaded(b, "!!document.querySelector('.page-actions [data-dialog=new]')")
    press(b, ".page-actions [data-dialog=new]")
    modal(b, "new")
    seen = []
    for kind in ("telegram", "bearer", "telegram"):
        choose(b, "field-type", kind)
        b.js("document.getElementById('field-type').dispatchEvent(new Event('change'))")
        seen.append(b.js("(() => { const hint = document.getElementById('field-production_token-telegram-hint');"
                         " return [!!hint.offsetParent, (document.getElementById('field-production_token')"
                         ".getAttribute('aria-describedby') || '').split(' ').includes(hint.id)]; })()"))
    shoot(b, "telegram-token")
    check(seen == [[True, True], [False, False], [True, True]],
          "New credential says of a Telegram bot's token, and of no other, where its chat goes", json.dumps(seen))
    b.key("Escape", "Escape", 27)


def the_scroll_bars_are_flowyard_s(b):
    """The system's own, grey, square and with arrows, lay over the round corner of a window (the owner, 27. 12.). The other
    parts hide them all, as every shot did: so nobody saw."""
    seen = Browser(WIDE, 640, scrollbars=True)
    browsers.append(seen)
    seen.goto(base + "/login")
    sign_in(seen)
    seen.goto(base + "/credentials")
    loaded(seen, "!!document.querySelector('.page-actions [data-dialog=new]')")
    press(seen, ".page-actions [data-dialog=new]")
    modal(seen, "new")
    seen.js("document.getElementById('new').scrollTop = 200")
    found = seen.js("(() => { const window_ = document.getElementById('new'), style = getComputedStyle(window_);"
                    " const bar = (part, name) => getComputedStyle(window_, `::-webkit-scrollbar${part}`)[name];"
                    " return [matchMedia('(hover: hover) and (pointer: fine)').matches, window_.offsetWidth - window_.clientWidth"
                    " - parseFloat(style.borderLeftWidth) - parseFloat(style.borderRightWidth), bar('-track', 'backgroundColor'),"
                    " bar('-thumb', 'borderRadius'), parseFloat(bar('-track', 'marginTop')) >= 16]; })()")
    _both_themes_and_a_phone(seen, "scroll-bars")
    check(found == [True, 12, "rgba(0, 0, 0, 0)", "999px", True],
          "a window's scroll bar is Flowyard's own, clear of the round corners", json.dumps(found))
    for theme in ("dark", "light"):  # the window as it is, never made as tall as the page: with the page's own bar
        seen.goto(base + "/settings?section=log")
        loaded(seen)
        seen.js(f"document.documentElement.dataset.theme = '{theme}'")
        time.sleep(0.3)
        seen.screenshot(str(out / f"{next(shots):02d}-scroll-bars-page-{theme}.png"))


def _a_chain_from_n8n(b, title, nodes):
    """A file as n8n exports it, its nodes (name, kind, version, parameters) one behind the other, imported on the overview;
    the editor opens on the new workflow."""
    names = [name for name, *_more in nodes]
    foreign = json.dumps({"name": title, "nodes": [
        {"parameters": parameters, "type": f"n8n-nodes-base.{kind}", "typeVersion": version, "position": [200 * at, 0], "id": name, "name": name}
        for at, (name, kind, version, parameters) in enumerate(nodes)],
        "connections": {one: {"main": [[{"node": two, "type": "main", "index": 0}]]} for one, two in zip(names, names[1:])}})
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    loaded(b, "!!document.querySelector('[data-dialog=import]')")
    press(b, "[data-dialog=import]")
    modal(b, "import")
    b.js("(() => { const data = new DataTransfer(); data.items.add(new File([" + json.dumps(foreign) + "], 'theirs.json',"
         " {type: 'application/json'})); document.getElementById('field-import-file').files = data.files; })()")
    press(b, "#import form[action='/workflows/import'] button[type=submit]")
    loaded(b, "location.pathname.endsWith('/editor')")


def a_form_comes_from_n8n(b):
    """It came as a step that does nothing, and the workflow had no start (the owner, 27. 12.): imported on the overview,
    opened in the editor, saved, filled in by a stranger, its answer read behind a condition on the page that ends it."""
    big = {"options": {}, "combinator": "and", "conditions": [{"id": "c", "leftValue": "={{ $json['How many'] }}", "rightValue": 2,
                                                              "operator": {"type": "number", "operation": "gt"}}]}
    _a_chain_from_n8n(b, "Orders of theirs", [
        ("Order", "formTrigger", 2.3, {"formTitle": "Walk order", "responseMode": "lastNode", "formFields": {"values": [
            {"fieldLabel": "Direct link", "fieldName": "URL", "requiredField": True}, {"fieldLabel": "How many", "fieldType": "number"}]}}),
        ("Many", "if", 2.2, {"conditions": big}),
        ("Thanks", "form", 1, {"operation": "completion", "completionTitle": "=Got {{ $json.URL }}",
                               "completionMessage": "={{ $('Order').item.json['How many'] }} pieces"})])
    flow = int(b.js("location.pathname").split("/")[2])
    loaded(b, "document.querySelectorAll('.editor-canvas [data-step]').length === 3")  # a note is a node of the canvas too
    unfinished = b.js("document.querySelector('.editor-bar')?.innerText || ''")
    shoot(b, "form-from-n8n")
    open_step(b, ".editor-canvas [data-step=n1]")
    loaded(b, "!!document.querySelector('[data-form-fields]')")
    window = b.js("[document.querySelectorAll('[data-form-field]').length, document.getElementById('param-path').value]")
    shoot(b, "form-from-n8n-window")
    b.key("Escape", "Escape", 27)
    _in_the_database(lambda db: _saved_and_on(db, flow))
    other = _fresh_browser()
    other.goto(base + "/form/walk-order")
    loaded(other, "!!document.querySelector('form[action=\"/form/walk-order\"]')")
    fill(other, "#field-form-url", "https://example.com/a")
    fill(other, "#field-form-how_many", "3")
    submitted(other, "form[action='/form/walk-order'] button[type=submit]")
    until(other, "document.querySelector('[data-form-state]')?.dataset.formState === 'ending'", timeout=30)
    ending = other.js("document.querySelector('main').innerText")
    check(window == [2, "walk-order"] and "Got https://example.com/a" in ending and "3 pieces" in ending,
          "a form of n8n starts the workflow here too: filled in, a condition read its number, its page its link",
          json.dumps([window, ending[:200], unfinished[:200]], ensure_ascii=False))


def more_steps_come_from_n8n(b):
    """Plan 89: a file with n8n's other nodes on the canvas as Flowyard's steps, one of them as two, one under the other; the
    window of each opens with what was set there."""
    _a_chain_from_n8n(b, "More of theirs", [
        ("Start", "manualTrigger", 1, {}),
        ("Orders", "postgres", 2.5, {"operation": "select", "schema": {"value": "public"}, "table": {"value": "orders"}, "options": {}}),
        ("In order", "sort", 1, {"sortFieldsUi": {"sortField": [{"fieldName": "total", "order": "descending"}]}, "options": {}}),
        ("Sums", "summarize", 1.1, {"fieldsToSummarize": {"values": [{"aggregation": "sum", "field": "total"}]}, "fieldsToSplitBy": "country",
                                    "options": {}}),
        ("Its day", "dateTime", 2, {"operation": "formatDate", "date": "={{ $json.day }}", "format": "custom", "customFormat": "dd.MM.yyyy", "options": {}}),
        ("Page", "html", 1.2, {"operation": "extractHtmlContent", "extractionValues": {"values": [
            {"key": "title", "cssSelector": "h1"}, {"key": "link", "cssSelector": "a", "returnValue": "attribute", "attribute": "href"}]}, "options": {}}),
        ("Tell them", "discord", 2, {"channelId": {"value": "1", "cachedResultName": "orders"}, "content": "={{ $json.title }}", "options": {}}),
        ("Issue", "jira", 1, {"project": {"value": "10000"}, "issueType": {"value": "10001", "cachedResultName": "Task"}, "summary": "={{ $json.title }}",
                              "additionalFields": {}})])
    loaded(b, "document.querySelectorAll('.editor-canvas [data-step]').length === 9")
    kinds = b.js("[...document.querySelectorAll('.editor-canvas [data-step]')].map((one) => one.innerText.trim().split('\\n').at(-1).trim())")
    time.sleep(0.5)
    shoot(b, "more-from-n8n")
    query = b.js("(async () => { const id = location.pathname.split('/')[2];"
                 " const found = await (await fetch(`/api/v1/workflows/${id}/definition`)).json();"
                 " return JSON.stringify([found.definition.nodes.map((one) => one.type), found.definition.nodes[1].params.query]); })()")
    types, statement = json.loads(query)
    windows = []
    for step, field in (("n2", "param-query"), ("n6", "param-field"), ("n7", "param-attribute"), ("n9", "param-summary")):
        open_step(b, f".editor-canvas [data-step={step}]")
        windows.append(until(b, f"!!document.getElementById('{field}')", timeout=5))
        b.key("Escape", "Escape", 27)
        until(b, "!document.querySelector('.settings-window')", timeout=5)
    check(types == ["manualTrigger", "postgres", "sort", "summarize", "dateTime", "html", "html", "discordSend", "jira"]
          and statement == 'SELECT * FROM "public"."orders" LIMIT 50' and all(windows),
          "n8n's other nodes come as Flowyard's steps, one as two (plan 89)", json.dumps([types, statement, windows, kinds], ensure_ascii=False))


def each_item_from_n8n_reads_its_own(b):
    """Plan 89, task 8: $('Customers').item behind a condition was the first customer for every mail. Imported, run in the editor;
    a field shows what it gives, and a node without a step stops the run with a note over it."""
    people = [{"id": number, "name": name} for number, name in enumerate(("Ada", "Bob", "Cyd"))]
    late = {"options": {}, "combinator": "and", "conditions": [{"leftValue": "={{ $json.id }}", "rightValue": 0, "operator": {"type": "number", "operation": "gt"}}]}
    _a_chain_from_n8n(b, "Mails of theirs", [
        ("Start", "manualTrigger", 1, {}), ("Customers", "code", 2, {"jsCode": f"return {json.dumps(people)}"}), ("Late", "filter", 2, {"conditions": late}),
        ("Number", "set", 3.4, {"assignments": {"assignments": [{"name": "no", "value": '={{ "No. " + $json.id }}', "type": "string"}]}, "options": {}}),
        ("Mail", "set", 3.4, {"assignments": {"assignments": [{"name": "text", "value": "={{ $json.no }}: {{ $('Customers').item.json.name }}", "type": "string"}]},
                              "options": {}}),
        ("Answer", "respondToWebhook", 1.1, {"respondWith": "text", "responseBody": "=For {{ $('Customers').item.json.name }}", "options": {}}),
        ("Which", "someoneElsesNode", 1, {"region": "eu"})])
    loaded(b, "document.querySelectorAll('.editor-canvas [data-step]').length === 7")
    press(b, "[data-run-button]")
    until(b, "document.querySelector('.editor-canvas [data-step=n7]')?.dataset.runStatus === 'error'", timeout=30)
    time.sleep(0.5)
    shoot(b, "items-from-n8n")
    seen = {}
    for step in ("n5", "n6"):
        open_step(b, f".editor-canvas [data-step={step}]")
        until(b, "!!document.querySelector('.settings-window .settings-data [data-items-view=json]')", timeout=10)
        press(b, ".settings-window .settings-data [data-items-view=json]")
        if step == "n6":
            until(b, "(document.querySelector('[data-preview=text]') || {}).textContent?.includes('For Bob')", timeout=10)
        seen[step] = b.js("document.querySelector('.settings-window').innerText")
        shoot(b, f"items-from-n8n-{step}")
        b.key("Escape", "Escape", 27)
        until(b, "!document.querySelector('.settings-window')", timeout=5)
    given, previewed = seen["n5"], seen["n6"]
    notes = b.js("[...document.querySelectorAll('.editor-canvas')].map((one) => one.innerText).join(' ')")
    check("For Bob" in previewed and "No. 1: Bob" in given and "No. 2: Cyd" in given and "someoneElsesNode" in notes and "eu" in notes,
          "each item from n8n reads its own of another step, a node without a step here stops the run and says what it was (plan 89)",
          json.dumps([previewed[-300:], given[-300:], notes[-500:]], ensure_ascii=False))


def _people_and_what_is_made_of_them(db):
    """Three people, a new item of each, and all of those put into one; behind each a step to write into, and a program."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    def step(id_, name, kind, x, y, params):
        return {"id": id_, "name": name, "type": kind, "type_version": 1, "position": [x, y], "credentials": {}, "settings": {}, "params": params}

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="People and letters")
    number = {"fields": [{"name": "no", "value": "{{ json.id }}"}], "keep_others": False}
    words = {"fields": [{"name": "text", "value": "x"}], "keep_others": False}
    nodes = [step("m", "Start", "manualTrigger", 0, 0, {}),
             step("p", "People", "code", 260, 0, {"mode": "all", "code": "return ['Ada', 'Bob', 'Cyd'].map((name, at) => ({ id: at + 1, name }))"}),
             step("n", "Number", "set", 520, 0, number), step("a", "Letter", "set", 780, -160, words), step("c", "Program", "code", 780, 160, {"mode": "each", "code": "return item;"}),
             step("t", "Together", "aggregate", 780, 0, {"mode": "items", "name": "all"}), step("b", "Report", "set", 1040, 0, words)]
    edges = [{"from": one, "output": "main", "to": other, "input": "main"} for one, other in ("mp", "pn", "na", "nc", "nt", "tb")]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def a_field_of_an_earlier_step_goes_in_as_it_can_be_read(b):
    """The owner, 28. 12.: Insert read the first item of an earlier step for every item. Now each its own; where a step between
    has put the items together nobody can tell which, and it is the first; into Code it goes as JavaScript."""
    flow = _in_the_database(_people_and_what_is_made_of_them)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")
    press(b, "[data-run-button]")
    until(b, "document.querySelector('.editor-canvas [data-step=b]')?.dataset.runStatus === 'success'", timeout=30)
    into = {"a": "[data-param=fields] .expr-field input", "b": "[data-param=fields] .expr-field input", "c": "[data-param=code] textarea"}
    written = {}
    for step, field in into.items():
        open_step(b, f".editor-canvas [data-step={step}]")
        source, box = ".settings-window [data-step-source]", f".settings-window {field}"
        until(b, f"!!document.querySelector('{source}')", timeout=10)
        if not until(b, "!!document.querySelector('.settings-window .settings-data [data-insert]')", timeout=2):
            press(b, ".settings-window .settings-data [data-items-view=schema]")
        for what in ("", "p"):  # its own input, then the people
            b.js(f"(() => {{ const s = document.querySelector('{source}'); s.value = '{what}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
            name = "name" if what else {"a": "no", "b": "all", "c": "no"}[step]
            if not until(b, f"!!document.querySelector('.settings-window .settings-data [data-insert={name}]')", timeout=10):
                continue
            b.js(f"(() => {{ const e = document.querySelector('{box}'); e.focus(); e.select(); }})()")
            press(b, f".settings-window .settings-data [data-insert={name}]")
            written[step, what] = b.js(f"document.querySelector('{box}').value")
            time.sleep(0.2)
        shoot(b, f"insert-of-an-earlier-step-{step}")
        if step == "c":  # what went in is no whole program
            b.js(f"(() => {{ const e = document.querySelector('{box}'); e.value = 'return item;'; for (const what of ['input', 'change'])"
                 " e.dispatchEvent(new Event(what, {bubbles: true})); })()")
        _escape_window(b)
    check(written == {("a", ""): "{{ json.no }}", ("a", "p"): '{{ origin["People"].name }}', ("b", ""): "{{ json.all }}", ("b", "p"): '{{ steps["People"][0].name }}',
                      ("c", ""): "item.no", ("c", "p"): 'steps["People"][0].name'},
          "Insert reads each item's own of an earlier step, its first where the items were put together, and writes JavaScript into Code",
          json.dumps({" ".join(key): value for key, value in written.items()}, ensure_ascii=False))
    press(b, "[data-run-button]")
    found = {}

    def ended():
        found.update({step: _in_the_database(lambda db, step=step: _output_of(db, flow, step)) for step in "ab"})
        return found["b"] not in (None, ["x"])

    happens(ended, timeout=30)
    check(found["a"] == ["Ada", "Bob", "Cyd"] and found["b"] == ["Ada"], "... and so the run has them: a letter to each by their name", json.dumps(found))


def _output_of(db, workflow_id, node_id):
    """What the last run of the workflow gave as `text` from the step."""
    from sqlalchemy import select

    from flowyard.models import Execution, ExecutionStep

    run = db.scalar(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()).limit(1))
    step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run.id, ExecutionStep.node_id == node_id))
    return [one["json"].get("text") for one in step.outputs.get("main", [])] if step else None


def _saved_and_on(db, workflow_id):
    """The imported workflow into production, turned on, as its owner does with Save."""
    from sqlalchemy import select

    from flowyard import workflow_versions
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    newest, _flow = workflow_versions.latest(db, owner, workflow_id)
    workflow_versions.save(db, owner, workflow_id, target="production", base_version=newest.number, definition=newest.definition)
    _production_on(db, workflow_id)


def a_file_of_a_form_is_seen_and_sent_on(b):
    """A form with a file alone: the item's data are empty, and nothing in the input or the output said how the file is called
    (the owner, 27. 12.)."""
    flow = _in_the_database(_a_form_with_a_file)
    other = _fresh_browser()
    other.goto(base + "/form/walk-file")
    loaded(other, "!!document.querySelector('form[action=\"/form/walk-file\"]')")
    other.js("(() => { const data = new DataTransfer(); data.items.add(new File(['hello there'], 'invoice.txt', {type: 'text/plain'}));"
             " document.querySelector('input[type=file]').files = data.files; })()")
    submitted(other, "form[action='/form/walk-file'] button[type=submit]")
    until(other, "document.querySelector('[data-form-state]')?.dataset.formState === 'sent'", timeout=30)
    run_id = _in_the_database(lambda db: _last_run(db, flow))
    b.viewport(WIDE, HEIGHT)
    seen = {}
    b.goto(base + f"/workflows/{flow}/runs/{run_id}")
    until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=n]')", timeout=20)
    for step in ("f", "n"):
        b.click(f".run-pane .run-canvas [data-step={step}]")
        until(b, "!!document.querySelector('.settings-window .items-view')", timeout=10)
        for view in ("schema", "table", "json"):
            b.js(f"document.querySelectorAll('.settings-window [data-items-view={view}]').forEach((one) => one.click())")
            until(b, f"[...document.querySelectorAll('.settings-window .items-view')].every((one) => one.querySelector('.items-{view}')"
                     " || one.innerText.includes('Nic sem nepřišlo'))", timeout=10)
            seen[step, view] = b.js("[...document.querySelectorAll('.settings-window .items-view')].map((one) =>"
                                    " (one.querySelector('.items-schema, .items-table, .items-json') || one).innerText.replace(/\\s+/g, ' ').trim())")
            shoot(b, f"file-of-a-form-{step}-{view}")
        files = b.js("[...document.querySelectorAll('.settings-window .items-file-key')].map((one) => one.textContent)")
        b.key("Escape", "Escape", 27)
        until(b, "!document.querySelector('.settings-window')", timeout=5)
        there = [text for view in ("schema", "table") for text in seen[step, view] if "Nic sem nepřišlo" not in text]  # a start has no input
        check(there and all("invoice" in text and "soubor" in text and "invoice.txt" in text for text in there)
              and files and set(files) == {"invoice"}, f"a file of a form is a field of the {'output' if step == 'f' else 'input'}, by the name a "
              "step takes it by", json.dumps([seen[step, "schema"], seen[step, "table"], files], ensure_ascii=False))
    # in the editor: a test send, then Insert at the file puts its name where the step takes one
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas [data-step=f]")
    loaded(b, "!!document.querySelector('[data-listen]')")
    check("Soubory jeho běhů" in b.js("document.querySelector('[data-files-hint]')?.textContent || ''"),
          "a form with a file says where to choose how long the files stay", "")
    press(b, "[data-listen]")
    until(b, "!!document.querySelector('[data-listening]')", timeout=5)
    b.key("Escape", "Escape", 27)
    other.goto(base + "/form-test/walk-file")
    loaded(other, "!!document.querySelector('input[type=file]')")
    other.js("(() => { const data = new DataTransfer(); data.items.add(new File(['hello there'], 'invoice.txt', {type: 'text/plain'}));"
             " document.querySelector('input[type=file]').files = data.files; })()")
    submitted(other, "form[action='/form-test/walk-file'] button[type=submit]")
    until(b, "['success', 'error', 'continued'].includes(document.querySelector('.editor-canvas [data-step=n]')?.dataset.runStatus)", timeout=20)
    open_step(b, ".editor-canvas [data-step=n]")
    until(b, "!!document.querySelector('.settings-window [data-items-view=schema]')", timeout=10)
    press(b, ".settings-window .settings-data [data-items-view=schema]")
    there = until(b, "!!document.querySelector('.settings-window [data-insert-file=invoice]')", timeout=10)
    if there:
        press(b, "[data-insert-file=invoice]")
        until(b, "document.getElementById('param-send_file')?.value === 'invoice'", timeout=5)
    shoot(b, "file-of-a-form-inserted")
    put = b.js("[document.getElementById('param-send_file')?.value, document.activeElement?.id]")
    check(put == ["invoice", "param-send_file"], "Insert at a file of the input puts its name into the setting that takes one",
          json.dumps([there, put, b.js("document.querySelector('.settings-window .settings-data')?.innerText || ''")[:300]], ensure_ascii=False))
    b.key("Escape", "Escape", 27)


def files_of_runs_are_cleaned(b):
    """Plan 90: a workflow says in its Details how long the files of its runs stay; Settings → Files shows them and deletes
    the chosen ones after a question; the run says then that its file is deleted."""
    flow = _in_the_database(lambda db: _named(db, "A file of a form"))
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}")
    time_shown = "!document.getElementById('field-files_time').closest('[data-shown-for]').hidden"
    before = b.js(time_shown)
    b.js("(() => { const one = document.getElementById('field-files_kept'); one.value = 'time'; one.dispatchEvent(new Event('change', {bubbles: true})); })()")
    shown = b.js(time_shown)
    b.js("document.getElementById('field-files_time').value = '2'")
    submitted(b, f"form[action='/workflows/{flow}'] button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    kept = b.js("['field-files_kept', 'field-files_time', 'field-files_time-unit'].map((id) => document.getElementById(id).value)")
    b.js("document.getElementById('field-files_kept').scrollIntoView({block: 'center'})")
    shoot(b, "files-kept")
    check([before, shown, kept] == [False, True, ["time", "2", "days"]], "a workflow keeps the files of its runs for the time chosen in its Details",
          json.dumps([before, shown, kept]))
    run_id = _in_the_database(lambda db: _last_run(db, flow))
    names = "[...document.querySelectorAll('[data-file-row] .cell-strong')].map((one) => one.textContent)"
    for width in (PHONE, WIDE):
        b.viewport(width, HEIGHT)
        b.goto(base + "/settings?section=files")
        look(b, "Settings → Files", "files", b.js("document.documentElement.dataset.theme"), width)
    there = b.js(names)
    leads = b.js("[...document.querySelectorAll('#files a')].map((one) => one.getAttribute('href'))")
    b.click("[data-tick-all]")
    ticked = b.js("[...document.querySelectorAll('tbody input[name=file]')].every((one) => one.checked || one.disabled)")
    submitted(b, "form[action='/settings/files/delete'] button[type=submit]")
    loaded(b, "document.getElementById('delete-files')?.open")
    asked = b.js("document.querySelector('#delete-files .dialog-title').textContent")
    shoot(b, "files-asked")
    submitted(b, "#delete-files button.danger")
    loaded(b, "!!document.querySelector('[data-toast]')")
    after = b.js(names)
    check("invoice.txt" in there and ticked and str(len(there)) in asked and not after and all(one.startswith("/settings") for one in leads),
          "Settings → Files lists the files of runs, opens none, and deletes the chosen ones after a question",
          json.dumps([there, ticked, asked, after, leads], ensure_ascii=False))
    b.goto(base + f"/workflows/{flow}/runs/{run_id}")
    until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=n]')", timeout=20)
    b.click(".run-pane .run-canvas [data-step=n]")
    until(b, "!!document.querySelector('.settings-window [data-file-deleted]')", timeout=10)
    said = b.js("[...document.querySelectorAll('.settings-window .items-file')].map((one) => [one.innerText.replace(/\\s+/g, ' '), !!one.querySelector('a')])")
    shoot(b, "file-deleted-in-its-run")
    check(said and all("invoice.txt" in text and "smazaný" in text and not download for text, download in said),
          "a run says that its file is deleted, with its name and size and no Download", json.dumps(said, ensure_ascii=False))
    b.key("Escape", "Escape", 27)


def _named(db, name):
    from sqlalchemy import select

    from flowyard.models import Workflow

    return db.scalar(select(Workflow.id).where(Workflow.name == name).order_by(Workflow.id.desc()).limit(1))


def _last_run(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Execution

    return db.scalar(select(Execution.id).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()).limit(1))


def _a_form_with_a_file(db):
    """Form start with a file alone → a call, in production."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="A file of a form")
    nodes = [{"id": "f", "name": "Form", "type": "formTrigger", "type_version": 1, "position": [0, 0], "credentials": {}, "settings": {},
              "params": {"path": "walk-file", "title": "Send a file", "fields": [
                  {"kind": "file", "label": "Your invoice", "name": "invoice", "required": True, "hint": "", "options": []}]}},
             {"id": "n", "name": "Send it on", "type": "httpRequest", "type_version": 1, "position": [260, 0], "credentials": {},
              "params": {"method": "POST", "url": "http://127.0.0.1:9/", "send_as": "form"}, "settings": {"on_error": "continue"}}]
    workflow_versions.save(db, owner, made.id, target="production", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes, "edges": [{"from": "f", "output": "main", "to": "n", "input": "main"}]})
    _production_on(db, made.id)
    return made.id


def _console_of(db, workflow_id, node_id):
    from sqlalchemy import select

    from flowyard.models import Execution, ExecutionStep

    run = db.scalar(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()).limit(1))
    step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run.id, ExecutionStep.node_id == node_id))
    return [run.id, step.log if step else None]


def _a_form_in_pages_with_a_check(db):
    """A form in two pages, a field shown by an earlier one, the browser's check; on in production."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Night form")

    def field(kind, name, label, required=False, options=(), show_if=None):
        found = {"kind": kind, "label": label, "name": name, "required": required, "hint": "", "options": list(options)}
        return {**found, "show_if": show_if} if show_if else found

    fields = [field("choice", "who", "I am", True, ["person", "company"]),
              field("text", "company", "Company", True, show_if={"field": "who", "is": "company"}),
              field("text", "vat", "VAT number"),  # plan 76: a field shown by a condition
              field("text", "country", "Country", show_if={"field": "vat", "operator": "starts_with", "is": "CZ"}),
              # names the browser's list of a form's fields has for itself (audit of 24. 12.)
              field("text", "length", "Length"), field("text", "item", "Item"),
              field("text", "why", "Why so long", True, show_if={"field": "length", "is": "big"}),
              field("page", "delivery", "Delivery"), field("text", "city", "City", True),
              field("file", "permit", "Permit", show_if={"field": "vat", "operator": "starts_with", "is": "CZ"}), field("file", "scan", "Scan")]
    nodes = [{"id": "f", "name": "Form", "type": "formTrigger", "type_version": 1, "position": [0, 0],
              "params": {"path": "night-form", "title": "Night order", "fields": fields, "captcha": "check"},
              "credentials": {}, "settings": {}}]
    for target, base_version in (("uat", 1), ("production", 2)):
        workflow_versions.save(db, owner, made.id, target=target, base_version=base_version,
                               definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": []})
    workflows.switch(db, owner, made.id, uat=True, production=True)
    return made.id


def the_night_of_5_december(b):
    """Plans 39-43: {{ vars.name }} in a field (marked in colour) and in Code, console.log in the step's record and on
    the run page; the minimap; Settings: the runs' files in a backup, the log sent on, Check for updates as a task."""
    flow = _in_the_database(_a_flow_with_vars_and_console)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    check(b.js("!!document.querySelector('[data-minimap] svg')"), "the canvas shows the whole workflow small in its "
          "corner (plan 43)")
    open_step(b, ".editor-canvas [data-step=s]")
    loaded(b, "!!document.querySelector('.settings-window')")
    marked = until(b, "document.querySelectorAll('.settings-window [data-expr-mirror] .expr-part').length === 2",
                   timeout=5)
    b.js("document.querySelector('.settings-window .settings-row .expr-field input').scrollLeft = 0")
    shoot(b, "expression-marked")
    check(marked, "a field's {{ }} are marked in colour (plan 43)",
          json.dumps(b.js("[...document.querySelectorAll('.settings-window .expr-part')].map((one) => one.textContent)")))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    press(b, "[data-run-button]")
    until(b, "/done|hotov/i.test(document.querySelector('.editor-status')?.textContent || '')", timeout=30)
    ran = _in_the_database(lambda db: _last_run_output(db, flow, "s"))
    check(ran[0] == "success" and ran[1]["main"][0]["json"].get("where") == "test-eu/uat",
          "{{ vars.region }} gives the project's variable as UAT has it (plan 39)", json.dumps(ran))
    run_id, lines = _in_the_database(lambda db: _console_of(db, flow, "c"))
    check(lines == ["seen 1 test-eu"], "console.log of Code reaches the step's record (plan 39)", json.dumps(lines))
    b.goto(base + f"/workflows/{flow}/runs/{run_id}")
    until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=c][data-run-status=success]')", timeout=20)
    b.click(".run-pane .run-canvas [data-step=c]")
    shown = until(b, "!!document.querySelector('.settings-window [data-step-console]')", timeout=10)
    shoot(b, "step-console")
    check(shown and "seen 1 test-eu" in b.js("document.querySelector('.settings-window [data-step-console]')"
                                             ".textContent"), "the run's step window shows its console (plan 39)")
    # the Code step checked as it is written (plan 81): the syntax from the server, names and n8n's here, a jump
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    open_step(b, ".editor-canvas [data-step=c]")
    loaded(b, "!!document.querySelector('.settings-window [data-code-field] textarea')")
    typed = ("(() => {{ const f = document.querySelector('.settings-window [data-code-field] textarea');"
             " f.value = {}; f.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")
    b.js(typed.format(json.dumps("const a = 1;\nreturn items.map(x => (x;")))
    syntax = until(b, "!!document.querySelector('[data-code-mark=syntax]')"
                      " && !!document.querySelector('[data-code-mirror] .code-squiggle')", timeout=10)
    said = b.js("document.querySelector('[data-code-mark=syntax]')?.textContent || ''")
    b.js(typed.format(json.dumps("const done = $(domain).isExecuted;\nreturn items.map((x) => ({ ...x, done: totl }));")))
    names = until(b, "!document.querySelector('[data-code-mark=syntax]')"
                     " && document.querySelectorAll('[data-code-mark=unknown]').length === 2"
                     " && document.querySelectorAll('[data-code-mark=n8n]').length === 1", timeout=10)
    shoot(b, "code-checked")
    b.js("document.querySelectorAll('[data-code-mark=unknown]')[1].click()")
    caret = b.js("(() => { const f = document.querySelector('.settings-window [data-code-field] textarea');"
                 " return [document.activeElement === f, f.value.slice(f.selectionStart, f.selectionEnd),"
                 " f.getAttribute('aria-invalid'),"
                 " f.getAttribute('aria-describedby').split(' ').some((id) => document.getElementById(id)?.matches('[data-code-marks]'))]; })()")
    check(syntax and "2" in said and names and caret == [True, "totl", "true", True],
          "the Code step marks its syntax, names nothing declares and n8n's as it is written; a finding puts the "
          "caret there (plan 81)", json.dumps([syntax, said, names, caret]))
    b.js(typed.format(json.dumps('console.log("seen", items.length, vars.night_region);\nreturn items;')))
    b.key("Escape", "Escape", 27)
    b.goto(base + "/settings?section=tasks")
    loaded(b, "!!document.querySelector('[data-task=update_check]')")
    check(b.js("!!document.querySelector('[data-task=backup] input[name=files]')"),
          "Settings → Tasks: Check for updates is a task, and Backups can take the runs' files (plans 41, 43)")
    # Where the backups go (plan 77): only the chosen place's fields
    shown = ("['.place-s3', '.place-azure', '.place-webdav', '.place-remote']"
             ".map((one) => !!document.querySelector('.backup-place-form ' + one).offsetParent)")
    kind = ("(() => {{ const s = document.querySelector('#field-place-kind'); s.value = '{}';"
            " s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    places = [b.js(shown)]
    for chosen in ("s3", "webdav"):
        b.js(kind.format(chosen))
        places.append(b.js(shown))
    b.js(kind.format("folder"))
    check(places == [[False, False, False, False], [True, False, False, True], [False, False, True, True]],
          "Settings → Tasks: where the backups go shows only the chosen place's fields (plan 77)", json.dumps(places))
    shoot(b, "tasks-night")
    b.goto(base + "/settings?section=log")
    loaded(b, "!!document.querySelector('[data-log-shipping]')")
    _both_themes_and_a_phone(b, "log-shipping")
    check(b.js("!!document.querySelector('form[action=\"/settings/log/app/shipping\"] select[name=kind]')"),
          "Settings → Log: the log can be sent on to OpenSearch, Elasticsearch or Logstash (plan 42)")
    the_three_logs(b)
    the_logs_rotate(b)
    where_one_is_signed_in(b)
    night = _in_the_database(_a_form_in_pages_with_a_check)
    b.goto(base + "/form/night-form")
    loaded(b, "!!document.querySelector('[data-form-page=\"1\"]')")
    start = b.js("({second: document.querySelector('[data-form-page=\"1\"]').hidden,"
                 " company: document.querySelector('[data-show-field=who]').hidden,"
                 " send: document.querySelector('.form-actions').hidden})")
    b.js("const who = document.querySelector('#field-form-who'); who.value = 'company';"
         " who.dispatchEvent(new Event('change', {bubbles: true}))")
    shown = b.js("!document.querySelector('[data-show-field=who]').hidden")
    fill(b, "#field-form-company", "ACME")
    # shown by a condition (plan 76): Country while the VAT number starts with CZ
    country = "document.querySelector('[data-show-field=vat]').hidden"
    vat = ("(() => {{ const e = document.querySelector('#field-form-vat'); e.value = '{}';"
           " e.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")
    b.js(vat.format("SK123"))
    by_condition = [b.js(country)]
    b.js(vat.format("CZ123"))
    by_condition.append(b.js(country))
    _both_themes_and_a_phone(b, "form-pages")
    b.js("(() => { const e = document.querySelector('#field-form-length'); e.value = 'big';"
         " e.dispatchEvent(new Event('input', {bubbles: true})); })()")
    named = b.js("!document.querySelector('[data-show-field=length]').hidden")
    # Enter in a field is Next, never Send: the page is checked, then the next one comes (audit of 24. 12.)
    b.js("document.querySelector('#field-form-why').focus()")
    b.enter()
    stayed = b.js("location.pathname === '/form/night-form' && !document.querySelector('[data-form-page=\"0\"]').hidden")
    fill(b, "#field-form-why", "It has to hold a door")
    b.js("document.querySelector('#field-form-why').focus()")
    b.enter()
    second = until(b, "location.pathname === '/form/night-form' && !document.querySelector('[data-form-page=\"1\"]').hidden",
                   timeout=5) and stayed
    check(start == {"second": True, "company": True, "send": True} and shown and second
          and by_condition == [True, False],
          "a form shows one page at a time and a field only when an earlier field has its value, or by a condition "
          "on it (plans 44, 76)", json.dumps([start, by_condition]))
    fill(b, "#field-form-city", "Brno")
    # a file over the instance's limit is said before it is sent (audit of 24. 12.)
    chosen = ("(() => {{ const e = document.querySelector('#field-form-{}'), files = new DataTransfer();"
              " files.items.add(new File([new Uint8Array({})], 'scan.pdf')); e.form.dataset.filesMax = 1000;"
              " e.files = files.files; e.dispatchEvent(new Event('change', {{bubbles: true}}));"
              " return e.validationMessage; }})()")
    too_big, fits = b.js(chosen.format("scan", 2000)), b.js(chosen.format("scan", 500))
    # one on a field that another answer has hidden is not sent, and counts no more; shown again, it does
    both = [b.js(chosen.format("permit", 700))]
    said = "document.querySelector('#field-form-scan').validationMessage"
    for number in ("SK123", "CZ123", "SK123"):
        b.js(vat.format(number) + "; document.querySelector('#field-form-vat').dispatchEvent(new Event('change', {bubbles: true}))")
        both.append(b.js(said))
    counted = bool(both[0]) and both[1] == "" and bool(both[2]) and both[3] == ""
    checked = until(b, "!!document.querySelector('input[name=pow_nonce]').value", timeout=60)
    b.js("(() => { const send = document.querySelector('.form-actions button[type=submit]'); send.click(); send.click(); })()")
    sent = until(b, "location.pathname.includes('/sent/')", timeout=20)
    check(checked and sent, "the browser's check that a person sends it lets the form go (plan 44)",
          b.js("location.pathname"))
    once = _in_the_database(lambda db: _runs_of(db, night))
    check(named and bool(too_big) and fits == "" and counted and once == 1, "a form: a condition on a field named length, files "
          "over the limit said before they are sent (one on a hidden field is not), a double click is one send (audit of 24. 12.)",
          json.dumps([named, too_big, fits, both, once], ensure_ascii=False))
    until(b, "!!document.querySelector('[data-form-state]:not([data-form-state=working])')", timeout=30)
    b.js("history.back()")
    until(b, "location.pathname === '/form/night-form' && !!document.querySelector('[data-form]')", timeout=10)
    time.sleep(0.5)
    left = steady(b, "[...document.querySelectorAll('.form-field input:not([type=checkbox]), .form-field select')].map((one) => one.value).join('')")
    # a check that was solved lets one send through: the form is another one from the server, with a check of its own
    anew = until(b, "!!document.querySelector('input[name=pow_nonce]').value", timeout=60)
    check(left == "" and anew, "Back after a send whose run has ended shows the form empty, for another one: the next person at the "
          "computer reads no answers (audit of 24. 12.)", json.dumps([left, anew]))
    back_while_the_run_works(b)


def _a_form_whose_run_takes_a_while(db):
    """Form -> Wait (4 s) -> Form ending with what came out."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Takes a while")

    def step(node_id, kind, name, params, x):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params,
                "credentials": {}, "settings": {}}

    fields = [{"name": "city", "label": "City", "kind": "text", "required": True, "hint": "", "options": []}]
    nodes = [step("f", "formTrigger", "Form", {"path": "slow-form", "title": "Slow", "fields": fields}, 0),
             step("w", "wait", "Wait", {"seconds": 4}, 280),
             step("e", "formEnding", "Ending", {"mode": "page", "title": "Done", "text": "Your number is 42 for {{ json.city }}"}, 560)]
    workflow_versions.save(db, owner, made.id, target="production", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes,
        "edges": [{"from": one, "output": "main", "to": other, "input": "main"} for one, other in (("f", "w"), ("w", "e"))]})
    workflows.switch(db, owner, made.id, production=True)
    return made.id


def back_while_the_run_works(b):
    """Plan 83 (the owner, 26. 12.): Back while the run works would lose what comes out, so it leads to the page that waits
    for it; once the run has ended it gives an empty form, for another send."""
    working = "document.querySelector('[data-form-state]')?.dataset.formState === 'working'"
    city = "document.querySelector('#field-form-city')?.value"
    page_id = "document.querySelector('[name=form_page]').value"

    def fill_in(name):
        b.goto(base + "/form/slow-form")
        loaded(b, "!!document.querySelector('[data-form]')")
        fill(b, "#field-form-city", name)

    def came_out(said):
        return until(b, f"document.querySelector('.form-ending-text')?.textContent.includes('{said}')", timeout=20)

    flow = _in_the_database(_a_form_whose_run_takes_a_while)
    fill_in("Brno")
    press(b, ".form-actions button[type=submit]")
    loaded(b, working)
    b.js("history.back()")
    kept = until(b, working, timeout=5) and until(b, "location.pathname.includes('/sent/')", timeout=5)
    out = came_out("Your number is 42 for Brno")
    b.js("history.back()")
    empty = until(b, f"location.pathname === '/form/slow-form' && {city} === ''", timeout=8) and steady(b, city) == ""
    fill(b, "#field-form-city", "Praha")
    press(b, ".form-actions button[type=submit]")
    again = came_out("Praha")
    runs = _in_the_database(lambda db: _runs_of(db, flow))
    check(kept and out and empty and again and runs == 2, "Back while a form's run works stays with what comes out; once it has "
          "ended it gives an empty form, sent as a run of its own (plan 83)", json.dumps([kept, out, empty, again, runs]))
    # "Skip to content" puts a # into the address: the form came back as its heading alone
    fill_in("Olomouc")
    b.js("location.hash = 'content'")
    press(b, ".form-actions button[type=submit]")
    came_out("Olomouc")
    b.js("history.back()")
    time.sleep(1)
    check(until(b, f"document.querySelector('[data-form]')?.checkVisibility() && {city} === ''", timeout=5),
          "Back gives an empty form also where the address has a #", b.js("location.href"))
    # an answer that never came: what was typed stays, and sent again it is the same send
    fill_in("Plzeň")
    sent = b.js(page_id)
    b.js(f"sessionStorage.setItem('flowyard:sent:/form/slow-form', '?' + {page_id})")
    b.goto(base + "/account")
    b.js("history.back()")
    until(b, "location.pathname === '/form/slow-form' && !!document.querySelector('[data-form]')", timeout=8)
    time.sleep(0.3)
    same = b.js(page_id)
    check(same == sent, "a send whose answer never came is the same send when it is sent again after Back", json.dumps([sent, same]))


def the_three_logs(b):
    """Plans 84 and 85 (the owner, 26. 12.): the audit log is the third log of Settings → Log, and each of the three can be sent
    on: its form shows the fields of the chosen target only, a test goes there and keeps it, what happens then follows by
    itself, and turned off, its last word is that."""
    from tests.fakes.http import serving

    got = []

    class Webhook(Handler):
        def do_POST(self):  # noqa: N802
            got.extend(json.loads(self.content()))
            self.answer(200, {})

    address = "/settings?section=log&log_kind=audit"
    b.viewport(WIDE, HEIGHT)
    b.goto(base + address)
    loaded(b, "!!document.querySelector('#audit-log [data-audit]')")
    chips = b.js("[...document.querySelectorAll('.chips .chip')].map((one) => [one.textContent, one.getAttribute('aria-current')])")
    check([one[1] for one in chips] == [None, None, "page"], "Settings → Log: the audit log is the third log (plan 84)", json.dumps(chips))
    _both_themes_and_a_phone(b, "audit-log")
    b.viewport(PHONE, HEIGHT)
    wide = b.js("[document.documentElement.scrollWidth, innerWidth]")
    b.viewport(WIDE, HEIGHT)
    check(wide[0] <= wide[1], "the audit log fits a phone", json.dumps(wide))
    choose(b, "log-area", "sign_in")
    fill(b, "#log-who", EMAIL.split("@")[0])
    submitted(b, "#audit-log .log-controls button", "!!document.querySelector('#audit-log')")
    events = b.js("[...new Set([...document.querySelectorAll('[data-audit]')].map((one) => one.dataset.audit.split('.')[0]))]")
    check(events == ["user"] and b.js("location.hash") == "#audit-log", "the audit log is filtered by who and what",
          json.dumps([events, b.js("location.href")]))
    shown = ("['url', 'index', 'auth', 'user', 'secret', 'addresses', 'every'].filter((one) =>"
             " document.querySelector(`#field-shipping-${one}`).checkVisibility())")
    seen = []
    for kind, auth in (("bulk", "none"), ("json", "basic"), ("json", "bearer"), ("email", "none"), ("telegram", "none")):
        choose(b, "field-shipping-kind", kind)
        choose(b, "field-shipping-auth", auth)
        seen.append(b.js(shown))
    check(seen == [["url", "index", "auth"], ["url", "auth", "user", "secret"], ["url", "auth", "secret"], ["addresses", "every"], ["every"]],
          "Send the log on shows only what the chosen target needs (plan 85)", json.dumps(seen))
    with serving(Webhook) as host:
        choose(b, "field-shipping-kind", "json")
        choose(b, "field-shipping-auth", "none")
        fill(b, "#field-shipping-url", f"http://{host}/in")
        b.js("document.querySelector('.log-shipping-form input[name=on]').checked = true")
        submitted(b, ".log-shipping-form button[formaction]", TOAST_ANNOUNCED)
        check([one["log"] for one in got] == ["audit"] and b.js("location.href").endswith(f"{address}#shipping"),
              "Test and save sends one line and stays at the log it was pressed at", json.dumps([got[:2], b.js("location.href")]))
        shoot(b, "audit-log-sent-on")
        b.goto(base + "/account")
        loaded(b)
        submitted(b, THEME_SWITCH)
        submitted(b, THEME_SWITCH)
        check(happens(lambda: any(one.get("action") == "user.theme_changed" and one["actor_email"] == EMAIL for one in got)),
              "what happens then follows to the webhook by itself", json.dumps([one.get("action") for one in got]))
        b.goto(base + address)
        loaded(b, "!!document.querySelector('[data-shipping-status]')")
        b.js("document.querySelector('.log-shipping-form input[name=on]').checked = false")
        submitted(b, ".log-shipping-form button:not([formaction])", TOAST_ANNOUNCED)
        check(happens(lambda: got[-1].get("action") == "log.shipping_changed" and '"on": false' in got[-1]["details"]),
              "turned off, the audit's last word is that", json.dumps(got[-1:]))
        check(not b.js("!!document.querySelector('[data-shipping-status]')"), "and the page says nothing of how the sending goes any more")


def the_logs_rotate(b):
    """Plan 88 (the owner, 26. 12.): each of the three logs rotates at so many MB or days, chosen in one row, or now, and the older
    ones are downloaded in the browser."""
    from flowyard.models import ApiRequest

    _in_the_database(lambda db: db.add(ApiRequest(key_name="Walk", method="GET", path="/api/v1/walked", status=200, duration_ms=1)))
    b.viewport(WIDE, HEIGHT)
    for name, said in (("app", "INFO"), ("api", "/api/v1/walked"), ("audit", "log.rotation_changed")):
        address, typed = f"/settings?section=log&log_kind={name}", ["30", "mb" if name == "api" else "days", "4"]
        b.goto(base + address)
        loaded(b, "!!document.querySelector('#rotation')")
        fill(b, "#field-rotation-at", typed[0])
        choose(b, "field-rotation-at-unit", typed[1])
        fill(b, "#field-rotation-backups", typed[2])
        submitted(b, "#rotation button[type=submit]", TOAST_ANNOUNCED)
        kept = b.js("['at', 'at-unit', 'backups'].map((one) => document.getElementById(`field-rotation-${one}`).value)")
        row = b.js("(() => { const [at, unit] = ['at', 'at-unit'].map((one) => document.getElementById(`field-rotation-${one}`).getBoundingClientRect());"
                   " return [Math.round(at.top - unit.top), Math.round(at.height - unit.height), unit.left > at.right]; })()")
        check(kept == typed and row == [0, 0, True] and b.js("location.href").endswith(f"{address}#rotation"),
              f"the {name} log rotates at a number of MB or days, in one row, saved where one was (plan 88)", json.dumps([kept, row]))
        press(b, "[data-dialog=rotate-now]")
        b.wait_for("document.getElementById('rotate-now').open")
        b.js("new Promise((done) => setTimeout(done, 400))")
        if name == "audit":
            shoot(b, "rotate-now")
        submitted(b, "#rotate-now button.danger", TOAST_ANNOUNCED)
        told = b.js("document.querySelector('.toast').innerText")
        older = b.js("(() => { const link = document.querySelector('#older-logs a[download]'); return fetch(link.href).then((one) => one.text()"
                     ".then((text) => [link.closest('tr').cells[0].innerText, one.headers.get('content-disposition'), text])); })()")
        check(said in older[2] and older[0] in older[1], f"rotated now, the {name} log stands among the older ones and is downloaded there",
              json.dumps([told, older[:2], older[2][-300:]], ensure_ascii=False))
        _both_themes_and_a_phone(b, f"older-logs-{name}")
    b.goto(base + "/settings?section=log&log_kind=api")
    check(b.js("!document.querySelector('#api-log .log-row')"), "and a new one began")


def where_one_is_signed_in(b):
    """Plan 86 (the owner, 26. 12.): My account lists where the account is signed in, and one of them can be signed out."""
    other = _fresh_browser()
    other.goto(base + "/login")
    loaded(other, "!!document.querySelector('input[name=email]')")
    sign_in(other)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/account")
    loaded(b, "!!document.querySelector('#sign-ins .sign-in-row')")
    listed = "[...document.querySelectorAll('.sign-in-row')].map((one) => [...one.cells].map((cell) => cell.innerText.trim()))"
    before = b.js(listed)
    _both_themes_and_a_phone(b, "sign-ins")
    submitted(b, ".sign-in-row form button", TOAST_ANNOUNCED)
    after = b.js(listed)
    check(before[0][0].startswith("Chrome") and before[0][1] == "127.0.0.1" and len(after) == len(before) - 1 and b.js("location.hash") == "#sign-ins",
          "My account lists where the account is signed in; one of them is signed out, and the page stays there (plan 86)",
          json.dumps([before, after]))
    other.goto(base + "/account")
    loaded(other)
    check(other.js("location.pathname") == "/login", "that browser is signed out", other.js("location.href"))


def _a_run_waiting_for_a_form(db):
    """A run of Invoices-like workflow waiting at a step Form, its request opened (the link's token returned)."""
    from sqlalchemy import select

    from flowyard import workflows
    from flowyard.models import User, utcnow
    from flowyard.runs import approvals, records

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Waits for a form")
    run = records.create(db, workflow=made, environment="uat", trigger_type="manualTrigger", start_node_id="m",
                         definition={"engine_version": 1, "settings": {}, "nodes": [], "edges": []},
                         version_number=None, triggered_by=owner.id)
    run.status = "waiting"
    fields = [{"kind": "text", "label": "City", "name": "city", "required": True, "hint": "", "options": []}]
    token = approvals.open(db, run.id, "f", mode="link", approvers=[], comment_on=False, valid_for=None,
                           remind_after=None, now=utcnow(), title="Your address", kind="form",
                           form={"title": "Your address", "description": "", "fields": fields, "send_label": ""})
    return run.id, token


def _form_values(db, run_id):
    from sqlalchemy import select

    from flowyard.models import Approval

    return db.scalar(select(Approval.values).where(Approval.execution_id == run_id))


def _a_flow_typed_into(db):
    """Start → Order (id) → Call, a POST; in UAT."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Typed and pressed")
    steps = [("m", "manualTrigger", "Start", {}), ("o", "set", "Order", {"fields": [{"name": "id", "value": "7"}]}),
             ("c", "httpRequest", "Call", {"method": "POST", "url": f"{base}/healthz"})]
    nodes = [{"id": at, "name": name, "type": kind, "type_version": 1, "position": [260 * number, 0], "params": params,
              "credentials": {}, "settings": {}} for number, (at, kind, name, params) in enumerate(steps)]
    edges = [{"from": one, "output": "main", "to": two, "input": "main"} for one, two in (("m", "o"), ("o", "c"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def typed_then_pressed(b):
    """The review of the audit of 24. 12.: what the first change puts above the window moves nothing while a press is on its
    way (Save and Run did nothing, nor did Add a row after a save); after a look at another tab the field has its keyboard;
    Insert goes into a JSON where the caret is, and the writing goes on there."""
    flow = _in_the_database(_a_flow_typed_into)
    value, rows = "[data-param=fields] .settings-row .expr-field input", "document.querySelectorAll('[data-param=fields] .settings-row').length"
    found = []
    for width in (1280, 1366, WIDE, 1920):
        b.viewport(width, HEIGHT)
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 3")
        open_step(b, ".editor-canvas [data-step=o]")
        until(b, f"!!document.querySelector('{value}')")
        b.click(value)
        b.type_text("1")
        press_slowly(b, "[data-save-menu]")
        found.append(until(b, "!!document.querySelector('[data-save=uat]') && !!document.querySelector('[data-unsaved]')", timeout=2))
        press(b, "[data-save=uat]")
        loaded(b, "!!document.querySelector('[data-save-dialog][open]')")
        press(b, "[data-save-confirm]")
        until(b, "/UAT/.test(document.querySelector('.editor-status').textContent) && !document.querySelector('[data-unsaved]')")
        before = b.js(rows)
        b.click(value)
        b.type_text("2")
        press_slowly(b, "[data-param=fields] [data-add-row]")
        found.append(until(b, f"{rows} === {before + 1}", timeout=2))
    check(all(found), "a press right after typing does what it says, at every width: the words above the window push nothing "
          "(the review of the audit)", json.dumps(found))
    b.viewport(1920, HEIGHT)
    b.goto(base + f"/workflows/{_in_the_database(_a_flow_typed_into)}/editor")
    loaded(b, f"{STEPS} === 3")
    press(b, "[data-run-button]")
    until(b, "document.querySelectorAll('.editor-canvas [data-run-status=success]').length >= 2", timeout=30)
    open_step(b, ".editor-canvas [data-step=c]")
    until(b, "!!document.querySelector('.settings-window [data-items-view=schema]')", timeout=10)
    b.click(".settings-window [data-items-view=schema]")
    b.click("#param-url")
    b.type_text("?n=")
    hidden = look_away(b)
    b.type_text("5")
    kept = b.js("[document.activeElement.id, document.querySelector('#param-url').value.endsWith('?n=5')]")
    b.js("(() => { const f = document.querySelector('#param-body'); f.scrollIntoView({block: 'center'}); f.focus(); })()")
    b.type_text('{"note": "order ", "lines": [1]}')
    b.js("(() => { const f = document.querySelector('#param-body'), at = f.value.indexOf('order ') + 6; f.setSelectionRange(at, at); })()")
    until(b, "!!document.querySelector('.settings-window [data-insert=id]')")
    b.click(".settings-window [data-insert=id]")
    time.sleep(0.3)
    b.type_text(" paid")
    b.js("document.activeElement.blur()")
    time.sleep(0.3)
    body = b.js("[JSON.parse(document.querySelector('#param-body').value).note, !document.querySelector('[data-param=body] .settings-problem')]")
    check(hidden and kept == ["param-url", True] and body == ["order {{ json.id }} paid", True], "after a look at another tab the "
          "field has the keyboard; Insert puts a field where the caret is in a JSON (the review of the audit)", json.dumps([hidden, kept, body]))
    errors.fresh(b)


def database_move_and_the_form_step(b):
    """Plans 48 and 49: Settings → Database shows the one used now and tests another (no real move here: it would
    restart the server under the walk-through); a run waiting at a step Form is filled through its link."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=database")
    loaded(b, "!!document.querySelector('[data-database]')")
    if b.js("!!document.querySelector('[data-database-variable]')"):  # FLOWYARD_DATABASE_URL decides (run_live.sh)
        _both_themes_and_a_phone(b, "settings-database")
        check(not b.js("!!document.querySelector('[data-database-move]')"),
              "Settings → Database: the variable decides, nothing is offered (plan 48)")
    else:
        on_sqlite = "SQLite" in b.js("document.querySelector('[data-database-now]').textContent")
        kinds = "[!!document.querySelector('.database-postgres').offsetParent," \
                " !!document.querySelector('.database-sqlite').offsetParent]"
        with_postgres = b.js(kinds)
        b.js("const kind = document.querySelector('#field-database-kind'); kind.value = 'sqlite';"
             " kind.dispatchEvent(new Event('change', {bubbles: true}))")
        with_sqlite = b.js(kinds)
        check(with_postgres == [True, False] and with_sqlite == [False, True],
              "Settings → Database shows only the fields of the kind chosen, SQLite's file with SQLite (plan 75)",
              json.dumps([with_postgres, with_sqlite]))
        _both_themes_and_a_phone(b, "settings-database")
        press(b, "[data-database-test]")
        until(b, "!!document.querySelector('main .problems, [data-database-result]')", timeout=15)
        shoot(b, "settings-database-tested")
        said = b.js("(document.querySelector('main .problems') || document.querySelector('[data-database-result]'))"
                    ".innerText")
        refused = ("uses now", "používá teď", "holds Flowyard's data", "už v ní jsou data")  # the same file: either
        check(any(one in said for one in refused) if on_sqlite else ("reachable and empty" in said
                                                                     or "odpovídá a je prázdná" in said),
              "Settings → Database tests a target: the one used now is refused, another empty one is welcome (plan 48)",
              said[:400])
    run_id, token = _in_the_database(_a_run_waiting_for_a_form)
    b.goto(base + f"/fill/{token}")
    loaded(b, "!!document.querySelector('#field-form-city')")
    _both_themes_and_a_phone(b, "form-step-fill")
    fill(b, "#field-form-city", "Brno")
    press(b, ".form-actions button[type=submit]")
    until(b, "!document.querySelector('#field-form-city')", timeout=10)
    values = _in_the_database(lambda db: _form_values(db, run_id))
    check(values == {"city": "Brno"}, "a form a run waits for is filled through its link (plan 49)", json.dumps(values))


def credentials_in_a_vault(b):
    """Plan 24, Task 5: a Vault connection (the fake server of the tests) with Test; a credential kept in it,
    made from a step's window and so of that one workflow; a run using it; the same credential refused in
    another workflow's run; a key removed in the vault stopping a run."""
    from tests.fakes import vaults

    fake = vaults.Vault()
    vault_server, vault_address = vaults.start(fake)
    echo = ThreadingHTTPServer(("127.0.0.1", 0), _EchoServer)
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    try:
        b.viewport(WIDE, HEIGHT)
        b.goto(base + "/settings?section=secret-stores")
        loaded(b, "!!document.querySelector('[data-dialog=new-store]')")
        press(b, "[data-dialog=new-store]")
        modal(b, "new-store")
        fill(b, "#field-name-new-store", "Walk Vault")
        choose(b, "field-kind-new-store", "vault")
        fill(b, "#field-address-new-store", vault_address)
        choose(b, "field-auth-new-store", "token")
        fill(b, "#field-token-new-store", fake.token)  # the test server's own, nothing real
        _both_themes_and_a_phone(b, "secret-store-new")
        press(b, "#new-store form[action='/settings/secret-stores'] button[type=submit]")  # not the dialog's close
        loaded(b, "!!document.querySelector('[data-store-test-button]')")
        store = int(b.js("document.querySelector('[id^=store-]').id.split('-')[1]"))
        press(b, f"#store-{store} [data-store-test-button]")
        loaded(b, "!!document.querySelector('[data-store-test]')")
        said = b.js("document.querySelector('[data-store-test]').textContent.trim()")
        _both_themes_and_a_phone(b, "secret-stores")
        check(said.startswith("Funguje") and fake.token not in b.js("document.documentElement.outerHTML"),
              "an admin connects a Vault and Test says it works, its token never on the page (plan 24)", said)
        flow = _in_the_database(lambda db: _a_flow_with_a_credential(db, echo.server_address[1], None, "Vault flow"))
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        open_step(b, ".editor-canvas [data-step=h]")
        loaded(b, "!!document.querySelector('[data-credential-new]')")
        editor_at = b.js("location.href")
        slot = b.js("document.querySelector('[data-credential-slot]').dataset.credentialSlot")
        # Plan 25: New credential opens a window over the editor, the editor stays where it is.
        press(b, "[data-credential-new]")
        until(b, "!!document.querySelector('[data-new-credential]')?.open"
                 " && !!document.querySelector('[data-new-credential-form]')", timeout=10)
        opened = b.js("""[location.href, document.querySelector('[data-whole-project]').checked,
          (document.querySelector('[data-only-workflow]') || {}).textContent?.trim(),
          document.querySelector('#nc-project').value, [...document.querySelectorAll('#nc-type option')].map(o => o.value),
          !!document.querySelector('.settings-window')]""")
        press(b, "[data-new-credential-create]")  # nothing typed: the name refused under its field
        until(b, "!!document.querySelector('#nc-name-error')", timeout=10)
        refused_name = b.js("[document.querySelector('#nc-name').getAttribute('aria-invalid'),"
                            " document.querySelector('#nc-name-error').textContent.trim()]")
        _typed(b, "#nc-name", "Vault token")
        choose(b, "nc-type", "bearer")  # the slot's first kind is Header
        choose(b, "nc-store", str(store))
        until(b, "!!document.querySelector('[data-new-credential] [data-secret-pick]')", timeout=10)
        _typed(b, "#nc-production-token", "vault-tok-789")
        _typed(b, "#nc-production-hosts", "127.0.0.1")
        b.js("document.querySelector('[data-environment=uat] .check-line input').click()")  # UAT uses production's
        # A phone of 390 px (review of plan 25, I3): the window inside the screen, nothing wider than it inside (a
        # long name of a workflow wraps, M1), Create reachable by scrolling the window.
        b.phone(390, 844)
        phone = b.js("""(() => {
          const d = document.querySelector('[data-new-credential]'), only = document.querySelector('[data-only-workflow]');
          const was = only.textContent;
          only.textContent = 'Only-for-the-workflow-with-a-very-long-name-and-no-space-in-it-at-all-'.repeat(2);
          const box = d.getBoundingClientRect(), inside = d.scrollWidth <= d.clientWidth;
          only.textContent = was;
          const create = document.querySelector('[data-new-credential-create]');
          create.scrollIntoView({block: 'nearest'});
          const button = create.getBoundingClientRect();
          return [box.left >= 0 && box.right <= innerWidth, inside,
                  button.top >= 0 && button.bottom <= innerHeight && button.right <= innerWidth]; })()""")
        b.desktop(WIDE, HEIGHT)
        _both_themes_and_a_phone(b, "credential-in-a-vault-new")
        press(b, "[data-new-credential-create]")
        until(b, "!document.querySelector('[data-new-credential]')", timeout=10)
        made = b.js(f"""[location.href, document.querySelector('#credential-{slot}').value, document.activeElement?.id,
          !!document.querySelector('.settings-window')]""")
        credential = int(made[1] or 0)
        check(opened[0] == editor_at and opened[1] is False and opened[2] == "Jen pro workflow Vault flow"
              and opened[3] == "Osobní" and opened[4] and "smtp" not in opened[4] and opened[5]
              and refused_name[0] == "true" and refused_name[1] and phone == [True, True, True]
              and made[0] == editor_at and credential and made[2] == f"credential-{slot}" and made[3]
              and [entry["data"] for entry in fake.entries.values() if entry["custom_metadata"].get("flowyard_own")]
              == [{"token": "vault-tok-789"}]
              and "vault-tok-789" not in b.js("document.documentElement.outerHTML"),
              "a credential made in a window over the editor (the address unchanged, an empty name refused under its"
              " field, the window inside a phone's width) is that workflow's, keeps its value in the vault and is chosen"
              " in the step (plans 24 and 25)", json.dumps([opened, refused_name, phone, made], ensure_ascii=False))
        press(b, "[data-credential-new]")
        until(b, "!!document.querySelector('[data-new-credential-form]')", timeout=10)
        b.js("document.querySelector('[data-new-credential]').focus()")
        b.key("z", "KeyZ", 90, modifiers=2)  # Ctrl+Z in the window: not the editor's undo behind it (review M5)
        _typed(b, "#nc-name", "Typed and left")
        b.key("Escape", "Escape", 27)
        until(b, "!document.querySelector('[data-new-credential]')", timeout=5)
        after_escape = b.js(f"[!!document.querySelector('.settings-window'), document.activeElement?.id,"
                            f" document.querySelector('#credential-{slot}').value]")
        press(b, "[data-credential-new]")
        until(b, "!!document.querySelector('[data-new-credential-form]')", timeout=10)
        again = b.js("document.querySelector('#nc-name').value")
        press(b, "[data-new-credential-close]")
        until(b, "!document.querySelector('[data-new-credential]')", timeout=5)
        check(after_escape == [True, f"credential-{slot}", str(credential)] and again == "",
              "Escape closes the window of a new credential only, the focus back on the step's list, Ctrl+Z in it undid"
              " nothing behind it; opened again it is empty (plan 25)", json.dumps([after_escape, again]))
        b.key("Escape", "Escape", 27)
        save_to(b, "uat")
        until(b, "[...document.querySelectorAll('.editor-bar .env-pill')].some(p => p.textContent.includes('v3'))",
              timeout=10)
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        _EchoServer.seen.clear()
        press(b, "[data-run-button]")
        until(b, "['success', 'error'].includes(document.querySelector('.editor-canvas [data-step=h]')?.dataset.runStatus)",
              timeout=20)
        check(_EchoServer.seen == ["Bearer vault-tok-789"], "a run reads the credential's value from the vault (plan 24)",
              json.dumps(_EchoServer.seen))
        press(b, "[data-tab=runs]")  # a run's step window is read only: no New credential there (plan 25)
        until(b, "!!document.querySelector('.run-pane .run-canvas [data-step=h]')", timeout=20)
        b.click(".run-pane .run-canvas [data-step=h]")
        until(b, "!!document.querySelector('.settings-window')", timeout=10)
        locked = b.js("[!!document.querySelector('.settings-window [data-credential-slot]'),"
                      " !!document.querySelector('.settings-window [data-credential-new]')]")
        b.key("Escape", "Escape", 27)
        check(locked == [True, False], "a read-only step window has its credential but no New credential (plan 25)",
              json.dumps(locked))
        try:  # another workflow naming it is refused at its save already (review of plan 24, minor 15)
            _in_the_database(lambda db: _a_flow_with_a_credential(db, echo.server_address[1], credential, "Other flow"))
            refused = None
        except Exception as error:  # noqa: BLE001 - DefinitionRefused with its problem
            refused = ["refused", str(error)]
        shared = _in_the_database(lambda db: _referencing(db, flow, store, _secret_box(), fake))
        keyed = _in_the_database(lambda db: _a_flow_with_a_credential(db, echo.server_address[1], shared,
                                                                      "Keyed flow"))
        fake.entries["flowyard/production/shared"]["custom_metadata"] = {}  # its key removed in the vault
        b.goto(base + f"/workflows/{keyed}/editor")
        loaded(b, f"{STEPS} === 2")
        press(b, "[data-run-button]")
        until(b, "document.querySelector('.editor-canvas [data-step=h]')?.dataset.runStatus === 'error'", timeout=20)
        stopped = _in_the_database(lambda db: _failed_step(db, keyed))
        check(refused == ["refused", "This credential belongs to another workflow."]
              and stopped == ["error", "The secret {secret} does not belong to this project or workflow."],
              "a credential of one workflow is refused in another workflow's save, and a key removed in the vault "
              "stops a run (plan 24)", json.dumps([refused, stopped], ensure_ascii=False))
        errors.fresh(b)
    finally:
        vault_server.shutdown()
        vault_server.server_close()
        echo.shutdown()
        echo.server_close()


def _kept_of(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Execution, ExecutionStep

    run = db.scalar(select(Execution.id).where(Execution.workflow_id == workflow_id).order_by(Execution.id.desc()))
    return json.dumps([step.outputs for step in db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run))],
                      ensure_ascii=False)  # •••• as it is


def the_editor_that_could_not_load(b):
    """Audit of 24. 12. 2026: Save and Export pressed in an editor whose workflow did not come failed without a word."""
    flow, other = _in_the_database(_a_flow_that_names_a_step), _fresh_browser()
    other.goto(base + "/login")
    loaded(other, "!!document.querySelector('input[name=email]')")
    sign_in(other, EMAIL, PASSWORD)
    other.command("Network.enable")
    other.command("Network.setBlockedURLs", urls=[f"*/api/v1/workflows/{flow}/definition*"])
    other.goto(base + f"/workflows/{flow}/editor")
    told = until(other, "!!document.querySelector('.editor-note[role=alert]')", timeout=10)
    check(told and other.js("!document.querySelector('[data-save-menu], [data-export-menu], [data-import-steps]')"),
          "an editor whose workflow could not be loaded says so and offers nothing that needs it (audit of 24. 12.)")
    other.command("Network.setBlockedURLs", urls=["*fragment=list*"])
    other.goto(base + "/")
    loaded(other, "!!document.querySelector('form[data-filters] input[type=search]')")
    search = ("(() => { const f = document.querySelector('form[data-filters] input[type=search]'); f.value = %s;"
              " f.dispatchEvent(new Event('input', {bubbles: true})); })()")
    other.js(search % "'a'")
    toast = "(document.querySelector('[data-toast] .toast-text') || {}).textContent || ''"
    failed = until(other, f"({toast}).includes('Seznam se nepodařilo načíst')")
    other.command("Network.setBlockedURLs", urls=[])
    other.js(search % "''")
    check(failed and until(other, "!document.querySelector('[data-toast]') && !document.querySelector('[data-list].is-loading')"),
          "a list that could not be loaded is said in a toast, gone once the list is there")


PLAIN_HOST = "flowyard.test"  # cdp.py leads it to this computer


def the_editor_over_plain_http(b):
    """Audit of 24. 12. 2026: many open Flowyard over http:// in their own network, where a page has no crypto.randomUUID and
    no clipboard: the editor opens there and takes a step."""
    flow = _in_the_database(_a_flow_that_names_a_step)
    plain, other = base.replace("127.0.0.1", PLAIN_HOST), _fresh_browser()
    other.goto(plain + "/login")
    loaded(other, "!!document.querySelector('input[name=email]')")
    sign_in(other, EMAIL, PASSWORD)
    other.goto(plain + f"/workflows/{flow}/editor")
    opened = until(other, f"{STEPS} === 3", timeout=15)
    if opened:
        press(other, "[data-add-step]")
        press(other, store_step(other, "set"))
    check(other.js("window.isSecureContext") is False and opened and until(other, f"{STEPS} === 4", timeout=5),
          "over plain http:// the editor opens and takes a step (audit of 24. 12.)", json.dumps([opened, other.js(STEPS)]))


def credentials_in_a_run(b):
    """Plan 21, Task 8: New credential on its page (a Bearer token with UAT values), its page never showing
    a value; a run of the editor uses its UAT value, which reaches the service and never what the run
    keeps (••••)."""
    theme = b.js("document.documentElement.dataset.theme")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        b.viewport(WIDE, HEIGHT)
        b.goto(base + "/credentials")
        loaded(b, "!!document.querySelector('.page-actions [data-dialog=new]')")
        press(b, ".page-actions [data-dialog=new]")
        modal(b, "new")
        hidden = b.js("[...document.querySelectorAll('#new [data-value-of]')].filter(e => !e.hidden)"
                      ".map(e => (e.querySelector('input, textarea, select') || {}).name)")
        fill(b, "#field-name", "Echo token")
        fill(b, "#field-production_token", "prod-tok-123")
        fill(b, "#field-production_hosts", "127.0.0.1")
        fill(b, "#field-uat_token", "uat-tok-456")
        fill(b, "#field-uat_hosts", "127.0.0.1")
        tick_whole_project(b)  # for the whole project, as credentials were before plan 24
        press(b, "#new form[action='/credentials'] button[type=submit]")  # not the dialog's own close button
        loaded(b, "location.pathname.startsWith('/credentials/')")
        page = text(b)
        check(hidden == ["production_token", "production_hosts", "uat_token", "uat_hosts"]  # hosts: a kind sent to them
              and "tok-" not in b.js("document.documentElement.outerHTML")
              and "token" in page and "127.0.0.1" in page,
              "New credential shows the fields of its kind and its page says which values are set, never a value (plan 21)",
              json.dumps([hidden, page[:200]], ensure_ascii=False))
        credential_page = b.js("location.pathname")
        credential_id = int(credential_page.rsplit("/", 1)[1])
        for width in (WIDE, PHONE):
            b.viewport(width, HEIGHT)
            b.goto(base + credential_page)
            look(b, "a credential's page", "credential", theme, width)
            b.goto(base + "/credentials")
            look(b, "the credentials", "credentials", theme, width)
        b.viewport(WIDE, HEIGHT)
        flow = _in_the_database(lambda db: _a_flow_with_a_credential(db, server.server_address[1], credential_id))
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        _EchoServer.seen.clear()
        press(b, "[data-run-button]")
        until(b, "document.querySelector('.editor-canvas [data-step=h]')?.dataset.runStatus === 'success'", timeout=20)
        kept = _in_the_database(lambda db: _kept_of(db, flow))
        check(_EchoServer.seen == ["Bearer uat-tok-456"] and "tok-" not in kept and "Bearer ••••" in kept,
              "a UAT run sends the credential's UAT value to its host and keeps it masked (plan 21)",
              json.dumps([_EchoServer.seen, kept[:300]], ensure_ascii=False))
        errors.fresh(b)
    finally:
        server.shutdown()
        server.server_close()


class _ProviderServer(Handler):
    """A fake OAuth2 provider: its page of consent leads back as the person agrees, its token address gives tokens."""
    asked: list[str] = []

    def do_GET(self):  # noqa: N802 - the name http.server calls
        query = {name: values[0] for name, values in parse_qs(urlsplit(self.path).query).items()}
        if self.path == "/favicon.ico":
            return self.answer(404)
        _ProviderServer.asked.append(self.path.partition("?")[0])
        back = f"{query.get('redirect_uri')}?state={quote(query.get('state', ''))}&code=agreed"
        self.answer(200, f'<!doctype html><title>Provider</title><a id="agree" href="{html.escape(back)}">Agree</a>'.encode(),
                    kind="text/html")
        return None

    def do_POST(self):  # noqa: N802
        _ProviderServer.asked.append(parse_qs(self.content().decode()).get("code", [""])[0])
        self.answer(200, {"access_token": "walk-access", "refresh_token": "walk-refresh", "expires_in": 3600})


def _an_oauth2_credential(db, port, box):
    from sqlalchemy import select

    from flowyard import instance_settings
    from flowyard.credentials import service
    from flowyard.models import Project, User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    project = db.scalar(select(Project.id).where(Project.owner_user_id == owner.id))
    instance_settings.set(db, "runs.http_allowed_hosts", INSIDE)  # the fake provider is internal
    return service.create(db, owner, box, project_id=project, name="Walk provider", type="oauth2",
                          production_hosts="127.0.0.1", uat_uses_production=True, production={
                              "grant": "authorization_code", "authorization_url": f"http://127.0.0.1:{port}/authorize",
                              "token_url": f"http://127.0.0.1:{port}/token", "client_id": "walk",
                              "client_secret": "walk-s3cret"}).id


def an_oauth2_credential_is_connected(b):
    """Connect goes to the provider's page and back in a real browser, which stops a form's redirect to another site
    (the pages' form-action 'self'; audit of 24. 12. 2026: the button did nothing in Chromium)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        b.viewport(WIDE, HEIGHT)
        credential = _in_the_database(lambda db: _an_oauth2_credential(db, server.server_address[1], _secret_box()))
        b.goto(base + f"/credentials/{credential}")
        loaded(b, "!!document.querySelector('[data-oauth-connect=production]')")
        press(b, "[data-oauth-connect=production]")
        loaded(b, "!!document.querySelector('#agree')")
        press(b, "#agree")
        loaded(b, "!!document.querySelector('[data-oauth-connected=production]')")
        check(_ProviderServer.asked == ["/authorize", "agreed"]
              and "walk-access" not in b.js("document.documentElement.outerHTML"),
              "Connect of an OAuth2 credential leads to the provider's page and back, connected",
              json.dumps(_ProviderServer.asked))
        errors.fresh(b)
    finally:
        server.shutdown()
        server.server_close()


def _a_flow_with_a_database(db, credential_id, box):
    from sqlalchemy import select

    from flowyard import instance_settings, workflow_versions, workflows
    from flowyard.credentials import service
    from flowyard.models import User
    from tests.test_sql_steps import _test_password

    instance_settings.set(db, "runs.http_allowed_hosts", INSIDE)  # the test database is internal
    owner = db.scalar(select(User).where(User.email == EMAIL))
    # the test server's password into the credential here, never through the page (nothing of it in the browser)
    service.update(db, owner, box, credential_id, production={"password": _test_password()})
    made = workflows.create(db, owner, name="Database flow")
    nodes = [{"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
              "credentials": {}, "settings": {}},
             {"id": "q", "name": "Ask the database", "type": "postgres", "type_version": 1, "position": [280, 0],
              "params": {"query": "SELECT %s::int + 1\n  AS answer", "parameters": [41]},
              "credentials": {"database": credential_id}, "settings": {}}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes,
        "edges": [{"from": "m", "output": "main", "to": "q", "input": "main"}]})
    return made.id


def _a_flow_to_debug(db):
    """Start → One (x) → Two (y) → Pause (Wait 3 s) → Done; Start → Side (z); One and Side into Join (a Merge)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Debug flow")

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params,
                "credentials": {}, "settings": {}}

    def setting(name, value):
        return {"fields": [{"name": name, "value": value}]}

    def into(source, target, entry="main"):
        return {"from": source, "output": "main", "to": target, "input": entry}

    nodes = [step("m", "manualTrigger", "Start", {}, 0), step("a", "set", "One", setting("x", "1"), 260),
             step("b", "set", "Two", setting("y", "2"), 520), step("w", "wait", "Pause", {"seconds": 3}, 780),
             step("d", "set", "Done", setting("done", "1"), 1040), step("c", "set", "Side", setting("z", "3"), 260, 220),
             step("j", "merge", "Join", {"mode": "append"}, 520, 220)]
    edges = [into("m", "a"), into("a", "b"), into("b", "w"), into("w", "d"), into("m", "c"), into("a", "j", "a"),
             into("c", "j", "b")]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1,
                           definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def debugging_step_by_step(b):
    """Plan 26: running step by step makes no run in the list; the next step shows its input before it runs; Run the
    steps before fills a Merge's inputs; a reload keeps (and follows) the debugging; Run is listed as before."""
    flow = _in_the_database(_a_flow_to_debug)
    listed = f"(async () => (await (await fetch('/api/v1/workflows/{flow}/runs')).json()).total)()"
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")

    def run_to(step_id):
        b.click(f".editor-canvas [data-step={step_id}]")
        loaded(b, "!!document.querySelector('[data-step-run-to]')")
        press(b, "[data-step-run-to]")

    run_to("a")
    until(b, "document.querySelector('.editor-canvas [data-step=a]').dataset.runStatus === 'success'", timeout=15)
    open_step(b, ".editor-canvas [data-step=b]")
    until(b, "!!document.querySelector('.settings-window [data-input-before-note]')", timeout=10)
    before = b.js("""[document.querySelector('.settings-window [data-input-before]').innerText.includes('x'),
      !!document.querySelector('.settings-window [data-input-before] .items-view'),
      !document.querySelector('.settings-window [data-run-before]')]""")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    run_to("b")
    until(b, "document.querySelector('.editor-canvas [data-step=b]').dataset.runStatus === 'success'", timeout=15)
    taken = b.js("!!document.querySelector('.editor-canvas [data-step=a] .step-run-reused')")
    count = b.js(listed)
    check(before == [True, True, True] and taken and count == 0,
          "the next step's window shows what goes into it before it runs, a run to it takes the data before, and "
          "running step by step lists no run (plan 26)", json.dumps([before, taken, count]))
    # Data of an earlier step before the step runs (plan 74; the owner, 9. 12.): Done has not run; its Data of offers the
    # steps leading to it that gave data (not Side, on another branch, nor Pause, not run), and One's field goes in
    # as origin["One"].x; Undo takes it back
    open_step(b, ".editor-canvas [data-step=d]")
    source = ".settings-window [data-input-before] [data-step-source]"
    until(b, f"!!document.querySelector('{source}')", timeout=10)
    press(b, ".settings-window [data-pin-last]")  # no run gave Done yet (plan 75)
    status = "(document.querySelector('.editor-status') || {}).textContent || ''"
    none_yet = until(b, f"{status}.includes('zatím nedal žádný běh')", timeout=10)
    offered = b.js(f"[...document.querySelectorAll('{source} option')].map((option) => option.value)")
    b.js(f"(() => {{ const s = document.querySelector('{source}'); s.value = 'a';"
         " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    until(b, "!!document.querySelector('.settings-window [data-input-before] [data-items-view]')", timeout=10)
    if not b.js("!!document.querySelector('.settings-window [data-input-before] [data-insert=x]')"):
        press(b, ".settings-window [data-input-before] [data-items-view=schema]")
    until(b, "!!document.querySelector('.settings-window [data-input-before] [data-insert=x]')", timeout=5)
    value = "document.querySelector('.settings-window [data-param=fields] .expr-field input')"
    b.js(f"(() => {{ const e = {value}; e.focus(); e.select(); }})()")
    press(b, ".settings-window [data-input-before] [data-insert=x]")
    earlier = b.js(f"{value}.value")
    press(b, ".settings-window [data-input-before] [data-items-view=table]")  # the view as it was
    _escape_window(b)
    b.key("z", "KeyZ", 90, modifiers=2)
    # ... and Two, which ran, has its Data of as before (EarlierData, shared): One's output instead of its input
    open_step(b, ".editor-canvas [data-step=b]")
    ran_source = ".settings-window [data-step-data=b] [data-step-source]"
    until(b, f"!!document.querySelector('{ran_source}')", timeout=10)
    b.js(f"(() => {{ const s = document.querySelector('{ran_source}'); s.value = 'a';"
         " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    after_run = until(b, "document.querySelectorAll('.settings-window [data-step-data=b] .items-view').length === 1"
                         " && document.querySelector('.settings-window [data-step-data=b] .items-view').innerText"
                         ".includes('x')", timeout=10)
    _escape_window(b)
    check({"", "a", "b"} <= set(offered) and not {"c", "j", "w", "d"} & set(offered)
          and earlier == '{{ origin["One"].x }}' and after_run and none_yet,
          "a step that has not run offers the data of the steps leading to it, and their fields go in as "
          "origin[...], as a step that ran does (plans 18, 74)", json.dumps([offered, earlier, after_run],
                                                                    ensure_ascii=False))
    open_step(b, ".editor-canvas [data-step=j]")
    until(b, "!!document.querySelector('.settings-window [data-run-before]')", timeout=10)
    missing = b.js("!!document.querySelector('.settings-window [data-input-before-missing]')")
    press(b, ".settings-window [data-run-before]")
    until(b, "document.querySelectorAll('.settings-window [data-input-before] .items-view').length === 2"
             " && !document.querySelector('.settings-window [data-input-before-missing]')", timeout=20)
    joined = b.js("[...document.querySelectorAll('.settings-window [data-input-before] .items-view')].map(e => e.innerText)")
    _both_themes_and_a_phone(b, "editor-input-before-a-step-runs")
    check(missing and len(joined) == 2 and "x" in joined[0] and "z" in joined[1]
          and b.js("document.querySelector('.editor-canvas [data-step=j]').dataset.runStatus") != "success",
          "Run the steps before fills both inputs of a Merge without running it (plan 26)", json.dumps([missing, joined]))
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    run_to("d")  # past a Wait of 3 s: the page reloaded meanwhile follows the run to its end
    until(b, "['queued', 'running'].includes(document.querySelector('.editor-canvas [data-step=d]')?.dataset.runStatus)"
             " || document.querySelector('.editor-canvas [data-step=w]')?.dataset.runStatus === 'running'", timeout=10)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")
    until(b, "document.querySelector('.editor-canvas [data-step=d]').dataset.runStatus === 'success'", timeout=20)
    followed = b.js("(document.querySelector('.editor-status') || {}).textContent || ''")
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")
    until(b, "document.querySelector('.editor-canvas [data-step=d]').dataset.runStatus === 'success'", timeout=10)
    open_step(b, ".editor-canvas [data-step=d]")
    kept = until(b, "!!document.querySelector('.settings-window [data-step-data=d] .items-view')", timeout=10)
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    check(kept and not followed.strip(),
          "a reload in the middle of a debug run follows it to its end, and after it the editor still shows its data "
          "(plan 26)", json.dumps([kept, followed]))
    press(b, "[data-run-button]")
    counted = 0
    for _attempt in range(40):  # until() reads a condition, not a promise: the API asked from here
        counted = b.js(listed)
        if counted:
            break
        time.sleep(0.5)
    check(counted == 1, "Run of the whole workflow is listed among the runs as before (plan 26)", json.dumps(counted))
    until(b, "!['queued', 'running'].includes(document.querySelector('.editor-canvas [data-step=w]').dataset.runStatus)"
             " && document.querySelector('.editor-canvas [data-step=d]').dataset.runStatus === 'success'", timeout=20)
    # Pin the last run's output (plan 75; the owner, 9. 12.): Done, not in the editor's last run (a run to One), pins
    # its output of the newest run that gave it (the whole run above: a run to a step replaces the person's older
    # ones, plan 26), the status naming that run; unpinned after
    run_to("a")
    until(b, "document.querySelector('.editor-canvas [data-step=a]').dataset.runStatus === 'success'"
             " && !document.querySelector('.editor-canvas [data-step=d]').dataset.runStatus", timeout=15)
    open_step(b, ".editor-canvas [data-step=d]")
    until(b, "!!document.querySelector('.settings-window [data-pin-last]')", timeout=10)
    apart = b.js("(() => { const [one, other] = ['last', 'type'].map((name) => document.querySelector(`.settings-window [data-pin-${name}]`)"
                 ".getBoundingClientRect()); return [Math.round(other.left - one.right), Math.round(other.top - one.bottom)]; })()")
    check(max(apart) >= 6, "the buttons that pin a step's output do not touch", json.dumps(apart))
    press(b, ".settings-window [data-pin-last]")
    pinned_last = until(b, "!!document.querySelector('.settings-window [data-pinned]')", timeout=10)
    said = b.js(status)
    # the pin shown as an output is (the owner, 11. 12.), not "did not run"
    shown_pin = b.js("[!!document.querySelector('.settings-window [data-pinned-output] .items-view'),"
                     " document.querySelector('.settings-window [aria-labelledby=settings-output-title]').innerText.includes('neběžel')]")
    if pinned_last:
        press(b, ".settings-window [data-unpin]")
        loaded(b, "!document.querySelector('.settings-window [data-pinned]')")
    _escape_window(b)
    check(pinned_last and "Připnut výstup běhu" in said and shown_pin == [True, False],
          "a step not in the editor's last run pins its output of the newest run that gave it, shown as an output "
          "(plan 75; the owner, 11. 12.)", json.dumps([pinned_last, said, shown_pin], ensure_ascii=False))
    # A step that did run in it offers both: its output there, and the one of the newest other run (the owner, 31. 12. 2026)
    if b.js("!!document.querySelector('.settings-window')"):
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=a]")
    until(b, "!!document.querySelector('.settings-window [data-pin]') && !!document.querySelector('.settings-window [data-pin-last]')", timeout=10)
    offered = b.js("['', '-last'].map((one) => document.querySelector(`.settings-window [data-pin${one}]`)?.textContent.trim())")
    press(b, ".settings-window [data-pin-last]")
    earlier = until(b, "!!document.querySelector('.settings-window [data-pinned]')", timeout=10)
    told = b.js(STATUS)
    if earlier:
        press(b, ".settings-window [data-unpin]")
        loaded(b, "!document.querySelector('.settings-window [data-pinned]')")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    check(offered == ["Připnout tento výstup", "Připnout výstup z předchozího běhu"] and earlier and "Připnut výstup běhu" in told,
          "a step that ran in the editor's last run can take an earlier run's output too", json.dumps([offered, earlier, told], ensure_ascii=False))
    # A pin overrides what the step gave in the last run, the only output until unpinned; a save drops every pin
    # (the owner, 11. 12.: pins are for trying out)
    open_step(b, ".editor-canvas [data-step=a]")
    until(b, "!!document.querySelector('.settings-window [data-pin-type]')", timeout=10)
    press(b, ".settings-window [data-pin-type]")
    _typed(b, ".settings-window [data-pin-typed] textarea", '{"pinned": "yes"}')
    press(b, ".settings-window [data-pin-typed-save]")
    until(b, "!!document.querySelector('.settings-window [data-pinned-output]')", timeout=10)
    output = b.js("document.querySelector('.settings-window [aria-labelledby=settings-output-title]').innerText")
    _escape_window(b)
    save_to(b, "uat")
    until(b, "(document.querySelector('.editor-status') || {}).textContent.includes('UAT')", timeout=15)
    after_save = [b.js("!!document.querySelector('.editor-canvas .step-mark-pinned')"),
                  b.js(f"(async () => Object.keys((await (await fetch('/api/v1/workflows/{flow}/pins')).json())"
                       ".pins).length)()")]
    check("pinned" in output and '"x"' not in output and "x\n1" not in output and after_save == [False, 0],
          "a pin overrides what the step gave, the only output until unpinned, and a save drops every pin "
          "(the owner, 11. 12.)", json.dumps([output[:200], after_save], ensure_ascii=False))
    errors.fresh(b)


def _flow_maker(db):
    """(step(), gives(), made()) for the small flows of a part: the owner's, saved to UAT."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params, "credentials": {}, "settings": {}}

    def gives(name, value):
        return {"fields": [{"name": name, "value": value}]}

    def made(name, nodes, *pairs):
        workflow = workflows.create(db, owner, name=name)
        edges = [{"from": one, "output": "main", "to": other, "input": "main"} for one, other in pairs]
        workflow_versions.save(db, owner, workflow.id, target="uat", base_version=1, definition={"engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
        return workflow.id

    return step, gives, made


def _flows_to_run_from_a_window(db):
    """A flow of four steps, whose third fails until it is mended; two with two starts, one that waits for long, and one whose last step reads what never came (plan 99)."""
    step, gives, made = _flow_maker(db)
    start = step("m", "manualTrigger", "Start", {}, 0)
    two_starts = [start, step("k", "scheduleTrigger", "Every day", {"cron": "0 5 * * *"}, 0, 180), step("a", "set", "Both", gives("x", "one"), 260)]
    return {"chain": made("Run from a window", [start, step("a", "set", "First", gives("x", "one"), 260), step("d", "set", "Divide", gives("y", "{{ 1 / 0 }}"), 520),
                                                step("z", "set", "Last", gives("done", "yes"), 780)], ("m", "a"), ("a", "d"), ("d", "z")),
            "starts": made("Two starts", two_starts, ("m", "a"), ("k", "a")), "fresh": made("Two other starts", two_starts, ("m", "a"), ("k", "a")),
            "long": made("Waits for long", [start, step("w", "wait", "Long", {"seconds": 120}, 260), step("z", "set", "Last", gives("done", "yes"), 520)], ("m", "w"), ("w", "z")),
            "rows": made("Of many rows", [start, *(step(f"r{count}", "set", f"{count} rows", {"fields": [{"name": f"f{one}", "value": "1"} for one in range(count)]}, 260, 120 * at)
                                                   for at, count in enumerate((1, 4, 10)))], ("m", "r1"), ("m", "r4"), ("m", "r10")),
            "never": made("Never gets there", [start, step("d", "set", "Divide", gives("y", "{{ 1 / 0 }}"), 260), step("z", "set", "Never", gives("x", "{{ json.y }}"), 520)], ("m", "d"), ("d", "z"))}


def _a_flow_that_waits_for_an_order(db):
    """An order comes, its price is pinned, and the letter reads the order itself."""
    step, gives, made = _flow_maker(db)
    return made("Waits for an order", [step("w", "webhookTrigger", "Order", {"path": "walk/order", "method": "POST"}, 0), step("p", "set", "Price", gives("eur", "9"), 260),
                                       step("l", "set", "Letter", gives("to", "{{ steps['Order'][0].body.who }}: {{ json.eur }}"), 520)], ("w", "p"), ("p", "l"))


THEME = "document.documentElement.dataset.theme"  # of the person, as the parts before have left it
POSTED = """(() => { window.posted = []; const real = window.fetch; window.fetch = (url, options) => {
    if (options?.method === 'POST') window.posted.push(String(url).split('/').pop()); return real(url, options); }; })()"""


def a_call_beside_pinned_data(b):
    """Review of plan 99: Run with an order that only a pinned step comes after ran at once, and the letter was to nobody; the call took the pins of
    the server, not those that the page shows; and two presses while it listened began two runs."""
    flow = _in_the_database(_a_flow_that_waits_for_an_order)
    window = ".settings-window"

    def opens(step):
        open_step(b, f".editor-canvas [data-step={step}]")
        loaded(b, f"document.querySelector('{window}')?.dataset.settingsStep === '{step}'")

    def pins(text):
        press(b, f"{window} [data-pin-type]")
        loaded(b, f"!!document.querySelector('{window} [data-pin-typed] textarea')")
        b.js(f"document.querySelector('{window} [data-pin-typed] textarea').focus()")
        b.type_text(text)
        press(b, "[data-pin-typed-save]")
        return until(b, f"!!document.querySelector('{window} [data-pinned]')", timeout=10)

    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    opens("p")
    kept = pins('{"eur": 1}')
    _escape_window(b)
    press(b, "[data-run-button]")
    waits = until(b, "!!document.querySelector('[data-listening-bar]')", timeout=10)
    opens("p")  # another price while it listens: the call takes what the page shows as it comes
    press(b, f"{window} [data-unpin]")
    until(b, f"!document.querySelector('{window} [data-pinned]')", timeout=10)
    other = pins('{"eur": 2}')
    time.sleep(1.5)  # it listens again a moment after the change
    _escape_window(b)
    opens("l")
    called = httpx.post(base + "/webhook-test/walk/order", json={"who": "Ada"}, timeout=10).status_code
    wrote = until(b, f"document.querySelector('{window} [aria-labelledby=settings-output-title]')?.innerText.includes('Ada: 2')", timeout=20)
    look(b, "a call's run beside pinned data", "editor-call-beside-pins", b.js(THEME), WIDE)
    check(kept and waits and other and called == 202 and wrote, "Run waits for the call though only a pinned step comes after the start, and the call takes the pins of the page",
          json.dumps([kept, waits, other, called, wrote, b.js(STATUS), b.js(f"document.querySelector('{window} [aria-labelledby=settings-output-title]')?.innerText")], ensure_ascii=False))
    # Pinned anew, and the server takes it no more: nothing may answer with what was there before (security review of 1.3.4)
    _escape_window(b)
    press(b, "[data-run-button]")
    until(b, "!!document.querySelector('[data-listening-bar]')", timeout=10)
    opens("p")
    b.js("""(() => { const real = window.fetch; window.fetch = (url, options) => options?.method === 'POST' && String(url).endsWith('/test-webhook')
        ? Promise.resolve(new Response('{}', { status: 413 })) : real(url, options); })()""")
    press(b, f"{window} [data-unpin]")
    said = until(b, "!document.querySelector('[data-listening-bar]')", timeout=5)
    time.sleep(0.5)
    called = httpx.post(base + "/webhook-test/walk/order", json={"who": "Ada"}, timeout=10).status_code
    check(said and called == 404, "once the page cannot listen with what it shows, nothing listens", json.dumps([said, called]))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    # Two presses while it listens: one run. The order is pinned, so that a run needs no call
    opens("w")
    pins('{"body": {"who": "Bob"}}')
    press(b, f"{window} [data-listen]")
    listens = until(b, "!!document.querySelector('[data-listening-bar]')", timeout=5)
    _escape_window(b)
    opens("l")
    b.js(POSTED)
    b.js(f"(() => {{ const run = document.querySelector('{window} [data-run-here]'); run.click(); run.click(); }})()")
    ran = until(b, f"{STATUS}.includes('hotový') && !document.querySelector('[data-listening-bar]')", timeout=20)
    posted = b.js("window.posted.filter((one) => one === 'runs')")
    check(listens and ran and posted == ["runs"], "two presses of Run while it listens begin one run", json.dumps([listens, ran, posted, b.js(STATUS)], ensure_ascii=False))
    _escape_window(b)
    errors.fresh(b)


def a_step_runs_from_its_window(b):
    """Plan 99 (the owner, 1. 1. 2027: "run the step also from the opened step, so that I need not open the node again when there is an error")."""
    flows = _in_the_database(_flows_to_run_from_a_window)
    window, output = ".settings-window", ".settings-window [aria-labelledby=settings-output-title]"
    run_here, more = f"{window} [data-run-here]", f"{window} [data-run-here-more]"

    def opens(flow, step, count):
        b.goto(base + f"/workflows/{flows[flow]}/editor")
        loaded(b, f"{STEPS} === {count}")
        open_step(b, f".editor-canvas [data-step={step}]")
        loaded(b, f"!!document.querySelector('{window}')")

    def says(text, timeout=20):
        return until(b, f"document.querySelector('{output}')?.innerText.includes({json.dumps(text)})", timeout=timeout)

    def runs_here():
        """Press Run once the run of before has ended for the page too: until then the button stops it, or is held for a moment."""
        loaded(b, f"(() => {{ const one = document.querySelector('{run_here}'); return one && !one.hasAttribute('aria-disabled') && one.textContent.includes('Spustit po'); }})()")
        press(b, run_here)

    def types(value):  # into the last field of the step's rows, and the field is not left
        b.js(f"(() => {{ const field = [...document.querySelectorAll('{window} [data-param=fields] .expr-field input')].at(-1); field.focus(); field.select(); }})()")
        b.type_text(value)

    def shown_step():
        return b.js(f"document.querySelector('{window}')?.dataset.settingsStep")

    def on_button():
        """Whether the keyboard is on the button still: what was pressed in the menu or among the starts is gone."""
        return b.js(f"document.activeElement === document.querySelector('{run_here}')")

    b.viewport(WIDE, HEIGHT)
    # To the step, with the window open: what it gave is there, and the step behind it did not run
    opens("chain", "a", 4)
    words = b.js(f"document.querySelector('{run_here}')?.textContent.trim()")
    press(b, run_here)
    gave = says("one")
    look(b, "a step run from its window", "editor-run-here", b.js(THEME), WIDE)
    runs = b.js("Object.fromEntries([...document.querySelectorAll('.editor-canvas [data-step]')].map((e) => [e.dataset.step, e.dataset.runStatus]))")
    check(words == "Spustit po tento krok" and gave and shown_step() == "a" and runs["a"] == "success" and runs["d"] != "success",
          "Run to this step in a step's window runs it and shows what it gave there", json.dumps([words, gave, shown_step(), runs], ensure_ascii=False))
    # One that fails, mended and run again without closing it: a value still being typed counts, and the step before it gives its data again
    opens("chain", "d", 4)
    press(b, run_here)
    failed = says("nešlo vyhodnotit")
    types("mended")
    runs_here()
    mended = says("mended") and not b.js(f"document.querySelector('{output}').innerText.includes('nešlo vyhodnotit')")
    taken = b.js("!!document.querySelector('.editor-canvas [data-step=a] .step-run-reused')")
    check(failed and mended and taken and shown_step() == "d", "a step that failed is mended and run again in its open window, and the steps before it do not run again",
          json.dumps([failed, mended, taken, shown_step()]))
    # Another step that failed: named with its error, and opened with one click. The window of Divide has the mended value, so it fails anew first
    types("{{ 1 / 0 }}")
    _escape_window(b)
    open_step(b, ".editor-canvas [data-step=z]")
    loaded(b, f"document.querySelector('{window}')?.dataset.settingsStep === 'z'")
    runs_here()
    named = until(b, f"!!document.querySelector('{window} [data-failed-at]')", timeout=20)
    told = b.js(f"(document.querySelector('{window} [data-failed-at]') || {{}}).innerText || ''")
    apart = b.js(f"(() => {{ const [one, other] = ['[data-failed-at] button', '[data-pin-type]'].map((name) => document.querySelector(`{window} ${{name}}`)?.getBoundingClientRect());"
                 " return one && Math.round(other.top - one.bottom); })()")
    look(b, "another step failed", "editor-run-here-failed", b.js(THEME), WIDE)
    if named:
        press(b, f"{window} [data-failed-at] button")
    there = until(b, f"document.querySelector('{window}')?.dataset.settingsStep === 'd'", timeout=5)
    check(named and "Divide" in told and "nešlo vyhodnotit" in told and apart >= 8 and there, "a step's window names another step that failed, and opens it",
          json.dumps([named, told, apart, there], ensure_ascii=False))
    # The whole workflow from the arrow; Escape closes the menu and leaves the window
    types("mended")
    loaded(b, f"!document.querySelector('{more}').disabled")
    press(b, more)
    offered = until(b, f"!!document.querySelector('{window} [role=menuitem]')", timeout=5)
    b.key("Escape", "Escape", 27)
    only_menu = until(b, f"!document.querySelector('{window} [role=menuitem]')", timeout=5) and shown_step() == "d"
    press(b, more)
    until(b, f"!!document.querySelector('{window} [role=menuitem]')", timeout=5)
    press(b, f"{window} [data-run-here-all]")
    whole = until(b, f"document.querySelector('.editor-canvas [data-step=z]').dataset.runStatus === 'success' && {STATUS}.includes('hotový')", timeout=20)
    listed = b.js(f"(async () => (await (await fetch('/api/v1/workflows/{flows['chain']}/runs')).json()).total)()")
    check(offered and only_menu and whole and listed == 1 and shown_step() == "d" and on_button(), "the arrow beside it runs the whole workflow, and Escape closes its menu alone",
          json.dumps([offered, only_menu, whole, listed, shown_step(), on_button()]))
    # Two starts: it asks in the window which one
    opens("starts", "a", 3)
    press(b, run_here)
    asked = until(b, f"!!document.querySelector('{window} [data-start-choice]')", timeout=5)
    names = b.js(f"[...document.querySelectorAll('{window} [data-start-choice] button')].map((one) => one.textContent.trim())")
    beside = b.js("!!document.querySelector('.editor-bar [data-start-choice]')")
    # the keyboard is on the first of them at once: a screen reader said nothing of them. The arrow puts them away for its menu
    on_first = b.js(f"document.activeElement === document.querySelector('{window} [data-start-choice] button')")
    press(b, more)
    until(b, f"!!document.querySelector('{window} [role=menuitem]')", timeout=5)
    one_menu = b.js(f"[!document.querySelector('{window} [data-start-choice]'), document.activeElement?.getAttribute('role')]")
    b.key("Escape", "Escape", 27)
    until(b, f"!document.querySelector('{window} [role=menuitem]')", timeout=3)
    if b.js(f"!document.querySelector('{window} [data-start-choice]')"):
        press(b, run_here)
        until(b, f"!!document.querySelector('{window} [data-start-choice]')", timeout=5)
    b.key("Escape", "Escape", 27)
    put_away = until(b, f"!document.querySelector('{window} [data-start-choice]')", timeout=3) and shown_step() == "a"
    if put_away:
        press(b, run_here)
        until(b, f"!!document.querySelector('{window} [data-start-choice]')", timeout=5)
    if asked:
        press(b, f"{window} [data-start-choice] button:last-of-type")
    chosen = says("one")
    began = b.js("document.querySelector('.editor-canvas [data-step=k]').dataset.runStatus")
    check(asked and names == ["Start", "Every day"] and not beside and put_away and chosen and began == "success" and on_button(), "with two starts the window asks which one begins",
          json.dumps([asked, names, beside, put_away, chosen, began, on_button()], ensure_ascii=False))
    # In the bar as well
    _escape_window(b)
    loaded(b, "(() => { const run = document.querySelector('[data-run-button]'); return !run.disabled && run.textContent.includes('Spustit'); })()")
    press(b, "[data-run-button]")
    until(b, "!!document.querySelector('.editor-bar [data-start-choice]')", timeout=5)
    in_bar = b.js("document.activeElement === document.querySelector('.editor-bar [data-start-choice] button')")
    b.key("Escape", "Escape", 27)
    until(b, "!document.querySelector('[data-start-choice]')", timeout=3)
    back = b.js("document.activeElement === document.querySelector('[data-run-button]')")
    check(on_first and one_menu == [True, "menuitem"] and in_bar and back, "the starts to choose from have the keyboard, give it back, and make room for the menu",
          json.dumps([on_first, one_menu, in_bar, back]))
    # Enter held down is one press, not a run stopped and begun again. Safari moves the focus from the menu to the window: the press still lands
    opens("chain", "a", 4)
    b.js(POSTED)
    b.js(f"document.querySelector('{run_here}').focus()")
    b.enter(held=2)
    says("one")
    until(b, f"{STATUS}.includes('hotový')", timeout=20)
    posted = b.js("window.posted.filter((one) => one === 'runs' || one === 'cancel')")
    loaded(b, f"!document.querySelector('{more}').disabled")
    press(b, more)
    until(b, f"!!document.querySelector('{window} [role=menuitem]')", timeout=5)
    b.js(f"document.querySelector('{window}').focus()")
    stays = b.js(f"new Promise((done) => setTimeout(() => done(!!document.querySelector('{window} [role=menuitem]')), 300))")
    b.click_at(*b.js("(() => { const title = document.querySelector('#settings-output-title').getBoundingClientRect(); return [title.left + 5, title.top + 5]; })()"))
    gone = until(b, f"!document.querySelector('{window} [role=menuitem]')", timeout=3)
    check(posted == ["runs"] and stays and gone, "a held Enter runs once, and the menu of the arrow stays until a press beside it, also in Safari", json.dumps([posted, stays, gone]))
    # While it goes on: Stop, and the output does not say that the step did not run
    opens("long", "z", 3)
    press(b, run_here)
    stops = until(b, f"document.querySelector('{run_here}')?.textContent.includes('Zastavit')", timeout=10)
    goes_on = says("běží", timeout=5) and not b.js(f"document.querySelector('{output}').innerText.includes('neběžel')")
    held = b.js(f"document.activeElement === document.querySelector('{run_here}')")
    time.sleep(1)
    press(b, run_here)
    ended = until(b, f"{STATUS}.includes('zastaven') && document.querySelector('{run_here}').textContent.includes('Spustit po tento krok')", timeout=15)
    check(stops and goes_on and held and ended, "while the run goes on the button stops it and keeps the focus", json.dumps([stops, goes_on, held, ended, b.js(STATUS)], ensure_ascii=False))
    # Once it ended no expression says that it is running: the last look at the run may bring nothing new but its end
    opens("never", "z", 3)
    b.js("""(() => { const real = window.fetch; let until = 0; window.fetch = async (url, options) => { const answer = await real(url, options);
        if (!/\\/runs\\/\\d+$/.test(url) || options?.method === 'POST') return answer;
        const run = await answer.json(); until = until || Date.now() + 2500;
        return new Response(JSON.stringify(Date.now() < until ? { ...run, status: 'running', error: null, error_step: null } : run), { status: answer.status, headers: { 'Content-Type': 'application/json' } }); }; })()""")
    press(b, run_here)
    note = f"(document.querySelector('{window} [data-param=fields] .settings-preview, {window} [data-param=fields] [data-preview]') || {{}}).textContent || ''"
    said_running = until(b, f"({note}).includes('běží')", timeout=10)
    until(b, f"{STATUS}.includes('selhal')", timeout=15)
    said_ended = until(b, f"({note}).includes('neběžel')", timeout=4)
    check(said_running and said_ended, "an expression says that its step did not run once the run ended, not that it is running still", json.dumps([said_running, said_ended, b.js(note)], ensure_ascii=False))
    # One that waits for an answer says so, and leads to where it can be stopped: as a debug run it is in no list. And while it is being stopped, an
    # expression that was changed shows its new result
    opens("never", "z", 3)
    b.js("""(() => { const real = window.fetch; window.runIs = { status: 'waiting', approval: { step: 'The boss' }, debug: true, error: null, error_step: null };
        window.fetch = async (url, options) => { const answer = await real(url, options); if (!/\\/runs\\/\\d+$/.test(url) || options?.method === 'POST') return answer;
        return new Response(JSON.stringify({ ...(await answer.json()), ...window.runIs }), { status: answer.status, headers: { 'Content-Type': 'application/json' } }); }; })()""")
    press(b, run_here)
    waits = until(b, f"document.querySelector('{output}').innerText.includes('The boss')", timeout=10)
    leads = b.js("!!document.querySelector('.editor-run-link')")
    opens("chain", "a", 4)
    b.js("""(() => { const real = window.fetch; window.fetch = async (url, options) => { const answer = await real(url, options); if (!/\\/runs\\/\\d+$/.test(url) || options?.method === 'POST') return answer;
        return new Response(JSON.stringify({ ...(await answer.json()), status: 'running', cancel_requested: true }), { status: answer.status, headers: { 'Content-Type': 'application/json' } }); }; })()""")
    press(b, run_here)
    until(b, f"document.querySelector('{run_here}').textContent.includes('Zastavuje')", timeout=10)
    types("{{ 20 + 3 }}")
    b.tab()
    shows = until(b, f"(document.querySelector('{window} [data-param=fields]') || {{}}).innerText.includes('23')", timeout=5)
    check(waits and leads and shows, "a run that waits is said and leads to its page, and one that is being stopped holds up no result of an expression", json.dumps([waits, leads, shows, b.js(STATUS)], ensure_ascii=False))
    # A phone: the button is in reach without scrolling, nothing sticks out
    b.viewport(PHONE, HEIGHT)
    opens("chain", "z", 4)
    at = b.js(f"(() => {{ const box = document.querySelector('{run_here}')?.getBoundingClientRect(); return box && [box.left >= 0, box.right <= innerWidth, box.top >= 0, box.bottom <= innerHeight]; }})()")
    look(b, "a step's window with Run on a phone", "editor-run-here", b.js(THEME), PHONE)
    loaded(b, f"!document.querySelector('{run_here}').hasAttribute('aria-disabled')")
    b.js(f"(() => {{ document.activeElement.blur(); document.querySelector('{run_here}').click(); }})()")  # as Safari, which gives a button it presses no focus
    until(b, f"{STATUS}.includes('hotový')", timeout=20)
    seen = says("yes") and until(b, f"(() => {{ const box = document.querySelector('{output} .items-view')?.getBoundingClientRect(); return box && box.top >= 0 && box.bottom <= innerHeight; }})()", timeout=5)
    look(b, "what the run gave, on a phone", "editor-run-here-gave", b.js(THEME), PHONE)
    check(at == [True, True, True, True] and seen, "on a phone the button stands at the top of the window, and what the run gave comes into view", json.dumps([at, seen]))
    # However long its settings are, and on a narrower phone: the data come a moment after the title, which had scrolled Run out of the window
    brought = []
    for width in (390, PHONE):
        b.viewport(width, HEIGHT)
        for count in (1, 4, 10):
            opens("rows", f"r{count}", 4)
            press(b, run_here)
            until(b, f"{STATUS}.includes('hotový') && !!document.querySelector('{output} .items-view')", timeout=20)
            time.sleep(0.6)
            brought.append(b.js(f"(() => {{ const box = document.querySelector('{output} .items-view').getBoundingClientRect(); return box.top >= 0 && box.bottom <= innerHeight; }})()"))
    b.viewport(PHONE, HEIGHT)
    check(brought == [True] * 6, "on a phone the output comes into view for a step of any length", json.dumps(brought))
    # One who scrolled on meanwhile, away from Run, is left where they read
    opens("chain", "z", 4)
    b.viewport(PHONE, 480)
    loaded(b, f"!document.querySelector('{run_here}').hasAttribute('aria-disabled')")
    b.js(f"(() => {{ document.querySelector('{run_here}').click(); const box = document.querySelector('{window}'); box.scrollTop = 170; window.readAt = box.scrollTop; }})()")
    until(b, f"{STATUS}.includes('hotový')", timeout=20)
    time.sleep(0.6)
    left_alone = b.js(f"[window.readAt, document.querySelector('{window}').scrollTop <= window.readAt + 5]")
    # Run the steps before with two starts: the choice is where it can be seen, not in the head that was scrolled away
    b.viewport(PHONE, HEIGHT)
    opens("fresh", "a", 3)
    b.viewport(PHONE, 480)
    press(b, f"{window} [data-run-before]")
    until(b, "!!document.querySelector('[data-start-choice]')", timeout=5)
    in_sight = b.js("(() => { const box = document.querySelector('[data-start-choice]')?.getBoundingClientRect(); return !!box && box.top >= 0 && box.bottom <= innerHeight; })()")
    b.key("Escape", "Escape", 27)
    stays_open = until(b, "!document.querySelector('[data-start-choice]')", timeout=3) and b.js(f"!!document.querySelector('{window}')")
    check(left_alone == [170, True] and in_sight and stays_open, "on a phone one who scrolled on is left there, and the starts of Run the steps before are in sight; Escape puts them away alone",
          json.dumps([left_alone, in_sight, stays_open]))
    # The narrow ones: the cross stays in its corner, and Delete the step does not take its place
    for width in (390, 360):
        b.viewport(width, HEIGHT)
        opens("chain", "a", 4)
        places = b.js(f"Object.fromEntries(Object.entries({{ name: '.settings-name-field', remove: '[data-remove-step]', close: '.settings-head > button:last-child', run: '[data-run-here]' }}).map(([key, one]) => {{"
                      f" const box = document.querySelector('{window} ' + one).getBoundingClientRect(); return [key, [box.left, box.right, box.top, box.bottom].map(Math.round)]; }}))")
        look(b, f"a step's window on a phone of {width} px", f"editor-run-here-{width}", b.js(THEME), width)
        in_corner = places["close"][0] >= places["remove"][1] and places["close"][3] <= places["run"][2] and width - places["close"][1] <= 40
        check(in_corner, f"at {width} px the cross of a step's window stays in its corner, beside Delete the step", json.dumps(places))
    b.viewport(WIDE, HEIGHT)
    _escape_window(b)
    errors.fresh(b)


def _flows_for_plan_28(db):
    """A manual flow saved only to production, one saved to both, and a Webhook that requires a token, saved to both
    and on in both (plan 28)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))

    def step(node_id, kind, name, params, x):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params,
                "credentials": {}, "settings": {}}

    def flow(start):
        return {"engine_version": 1, "settings": {}, "nodes": [start, step("s", "set", "Note", {
            "fields": [{"name": "n", "value": "1"}]}, 260)], "edges": [{"from": start["id"], "output": "main", "to": "s",
                                                                         "input": "main"}]}

    manual = flow(step("m", "manualTrigger", "Start", {}, 0))
    hook = flow(step("w", "webhookTrigger", "Hook", {"path": "walk/tokened", "method": "POST", "auth": "token"}, 0))
    made = {}
    for key, name, content, targets in (("production_only", "Production only flow", manual, ("production",)),
                                        ("both", "Both environments flow", manual, ("uat", "production")),
                                        ("off", "Production off flow", manual, ("production",)),
                                        ("tokened", "Tokened flow", hook, ("uat", "production"))):
        workflow = workflows.create(db, owner, name=name)
        base = 1
        for target in targets:
            base = workflow_versions.save(db, owner, workflow.id, target=target, base_version=base,
                                          definition=content).number
        workflows.switch(db, owner, workflow.id, production=key != "off", uat="uat" in targets or None)
        made[key] = workflow.id
    return made


def run_environments_and_webhook_tokens(b):
    """Plan 28: Run on the workflow's page runs production when only production can run, a menu chooses when both
    can; a Webhook that requires a token shows its two tokens to its editor, refuses a call without the right one,
    and New token stops the old one at once."""
    import httpx

    flows = _in_the_database(_flows_for_plan_28)
    environment = "(async (id) => (await (await fetch('/api/v1/runs/' + id)).json()).environment)"
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flows['production_only']}")
    loaded(b, "!!document.querySelector('.page-actions')")
    label = b.js("(document.querySelector('.page-actions form.run-start button') || {}).textContent || ''").strip()
    address = _run_in_the_window(b, ".page-actions form.run-start button")
    until(b, "document.querySelector('[data-run-result-text]').textContent.includes('proběhl')", timeout=20)
    said = [b.js("document.querySelector('[data-run-result-text]').textContent")]
    first = b.js(f"{environment}({json.dumps(address.split('/runs/')[1])})")
    b.key("Escape", "Escape", 27)
    press(b, ".page-actions [data-dialog=runs-window]")  # Runs after a run of the page lists it (plans 28b, 28c)
    frame = "document.querySelector('#runs-window .runs-frame').contentDocument"
    until(b, f"!!({frame}) && !!({frame}).querySelector('.runs-list [data-run-pick]')", timeout=20)
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('#runs-window[open]')")
    check(label in ("Run in production", "Spustit v produkci") and first == "production" and "Běh proběhl" in said[0],
          "a workflow only in production: Run says so, runs production and its window says it succeeded (plans 28, 28b)",
          json.dumps([label, first, said], ensure_ascii=False))
    b.js("(() => { const ask = window.fetch; window.fetch = (...given) => String(given[0]).startsWith('/api/v1/runs/')"
         " ? new Promise((go) => setTimeout(go, 1500)).then(() => ask(...given)) : ask(...given); })()")
    _run_in_the_window(b, ".page-actions form.run-start button")
    b.key("Escape", "Escape", 27)
    check(until(b, "[...document.querySelectorAll('[data-toast] .toast-text')].some((one) => one.textContent.includes('Běh proběhl'))", timeout=10),
          "the window of a run closed before its end: a toast says how it ended (plan 28b)")
    b.goto(base + f"/workflows/{flows['off']}")  # a refusal is said in the window (plan 28b, Review Focus 3)
    press(b, ".page-actions form.run-start button")
    until(b, "document.querySelector('[data-run-result-text]').textContent.includes('nespustil')", timeout=10)
    said.append(b.js("document.querySelector('[data-run-result-text]').textContent"))
    check("vypnutá" in said[-1] and b.js(f"!document.querySelector('{RUN_LINK}')"),
          "Run refused (production off) says why in its window, with no run to open (plan 28b)", said[-1])
    b.goto(base + f"/workflows/{flows['both']}")
    loaded(b, "!!document.querySelector('[data-run-menu]')")
    press(b, "[data-run-menu] > summary")
    loaded(b, "document.querySelector('[data-run-menu]').open")
    until(b, "document.activeElement?.value === 'uat'")  # the first item takes the focus once it opened (its toggle)
    offered = b.js("[[...document.querySelectorAll('[data-run-menu] button')].map(x => x.value),"
                   " document.activeElement?.value || '']")
    b.key("ArrowDown", "ArrowDown", 40)
    moved = b.js("document.activeElement?.value || ''")
    _both_themes_and_a_phone(b, "workflow-run-menu")
    b.key("Escape", "Escape", 27)
    closed = b.js("[!document.querySelector('[data-run-menu]').open, document.activeElement?.tagName]")
    press(b, "[data-run-menu] > summary")
    until(b, "document.activeElement?.value === 'uat'")
    b.tab()
    b.tab()  # past its last item: the menu closes (review of plan 28, minor 6)
    closed.append(b.js("!document.querySelector('[data-run-menu]').open"))
    press(b, "[data-run-menu] > summary")
    loaded(b, "document.querySelector('[data-run-menu]').open")
    second = b.js(f"{environment}({json.dumps(_run_in_the_window(b, '[data-run-menu] button[value=production]').split('/runs/')[1])})")
    check(offered == [["uat", "production"], "uat"] and moved == "production" and closed == [True, "SUMMARY", True]
          and second == "production",
          "Run's menu offers UAT and production, moves with the arrows, closes with Escape, and runs production",
          json.dumps([offered, moved, closed, second]))
    b.goto(base + f"/workflows/{flows['tokened']}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas [data-step=w]")
    token_of = "((document.querySelector('.settings-window [data-token={}] input') || {{}}).value || '')"
    until(b, f"{token_of.format('production')}.startsWith('fy_wh_') && {token_of.format('uat')}.startsWith('fy_wh_')",
          timeout=10)
    tokens = {kind: b.js(token_of.format(kind)) for kind in ("production", "uat")}
    b.js("document.querySelector('[data-webhook-tokens]').scrollIntoView({block: 'center'})")
    _both_themes_and_a_phone(b, "editor-webhook-tokens")
    address = base + "/webhook/walk/tokened"
    calls = [httpx.post(address, json={}, timeout=20).status_code,
             httpx.post(address, json={}, headers={"Authorization": f"Bearer {tokens['uat']}"}, timeout=20).status_code,
             httpx.post(address, json={}, headers={"Authorization": f"Bearer {tokens['production']}"}, timeout=20).status_code]
    press(b, ".settings-window [data-token-renew=production]")
    loaded(b, "!!document.querySelector('.settings-window [data-token-renew-yes=production]')")
    press(b, ".settings-window [data-token-renew-yes=production]")
    until(b, f"{token_of.format('production')} !== {json.dumps(tokens['production'])}"
             f" && {token_of.format('production')}.startsWith('fy_wh_')", timeout=10)
    renewed = b.js(token_of.format("production"))
    calls += [httpx.post(address, json={}, headers={"Authorization": f"Bearer {tokens['production']}"}, timeout=20).status_code,
              httpx.post(address, json={}, headers={"Authorization": f"Bearer {renewed}"}, timeout=20).status_code]
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    check(tokens["production"] != tokens["uat"] and calls == [401, 401, 202, 401, 202],
          "a Webhook that requires a token shows its two tokens, refuses a call without its production token, and a "
          "new token stops the old one (plan 28)", json.dumps(calls))


def _both_themes_and_a_phone(b, name):
    """Shots of what is open: the theme of the page, the other theme, and a phone (review of plan 22)."""
    theme = b.js("document.documentElement.dataset.theme")
    shoot(b, name)
    b.js("document.documentElement.dataset.theme = " + json.dumps("light" if theme == "dark" else "dark"))
    time.sleep(0.3)  # the colours' transitions (0.15 s) end first: a shot mid-way shows pale buttons (plan 29)
    shoot(b, f"{name}-other-theme")
    b.js("document.documentElement.dataset.theme = " + json.dumps(theme))
    b.viewport(PHONE, HEIGHT)
    shoot(b, f"{name}-phone")
    b.viewport(WIDE, HEIGHT)


def services_in_a_run(b):
    """Plan 22, Task 8: a credential of a service (PostgreSQL) made on its page with its own fields, and the
    step PostgreSQL asking the test database in a run of the editor."""
    if not os.environ.get("PGPASSFILE"):
        left_out.append("services in a run: no PostgreSQL server for the tests (PGPASSFILE)")
        return
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/credentials")
    loaded(b, "!!document.querySelector('.page-actions [data-dialog=new]')")
    press(b, ".page-actions [data-dialog=new]")
    modal(b, "new")
    choose(b, "field-type", "postgres")
    b.js("document.getElementById('field-type').dispatchEvent(new Event('change'))")
    shown = b.js("[...document.querySelectorAll('#new [data-value-of]')].filter(e => !e.hidden)"
                 ".map(e => (e.querySelector('input, textarea, select') || {}).name)")
    sent = b.js("[...new FormData(document.querySelector('#new form[action=\\'/credentials\\']')).keys()]"
                ".filter(k => k.endsWith('_ssl') || k.endsWith('_security'))")
    fill(b, "#field-name", "Test database")
    fill(b, "#field-production_host", os.environ.get("FLOWYARD_TEST_PG_HOST", "localhost"))
    fill(b, "#field-production_database", "postgres")
    fill(b, "#field-production_user", os.environ.get("FLOWYARD_TEST_PG_USER", "postgres"))
    choose(b, "field-production_ssl-postgres", "disable")
    b.js("document.querySelector('#new input[name=uat_uses_production]').checked = true")
    _both_themes_and_a_phone(b, "service-credential-new")
    tick_whole_project(b)  # for the whole project, as credentials were before plan 24
    press(b, "#new form[action='/credentials'] button[type=submit]")
    loaded(b, "location.pathname.startsWith('/credentials/')")
    page = text(b)
    press(b, "[data-dialog=edit]")
    modal(b, "edit")
    removable = b.js("[...document.querySelectorAll('#edit input[name$=__clear]')].map(e => e.name)")
    _both_themes_and_a_phone(b, "service-credential-edit")
    b.key("Escape", "Escape", 27)
    check(removable == [],  # its port and password are optional, neither was written
          "Edit offers no box to remove a value that is not optional or not set (review of plan 22)", json.dumps(removable))
    check(shown == ["production_host", "production_port", "production_database", "production_user", "production_password",
                    "production_ssl", "uat_host", "uat_port", "uat_database", "uat_user", "uat_password", "uat_ssl"]
          and sent == ["production_ssl", "uat_ssl"] and "database, host, ssl, user" in page,
          "New credential of a service shows its own fields, its host among them, its TLS from its own list "
          "(the other kinds' not sent), and no list of hosts (plan 22)",
          json.dumps([shown, sent, page[:200]], ensure_ascii=False))
    credential_id = int(b.js("location.pathname").rsplit("/", 1)[1])
    flow = _in_the_database(lambda db: _a_flow_with_a_database(db, credential_id, _secret_box()))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    press(b, "[data-run-button]")
    until(b, "['success', 'error'].includes(document.querySelector('.editor-canvas [data-step=q]')?.dataset.runStatus)",
          timeout=20)
    kept = _in_the_database(lambda db: _kept_of(db, flow))
    check('"answer": 42' in kept, "the step PostgreSQL asks the database with a parameter in a run (plan 22)", kept[:300])
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(2)")
    loaded(b, "!!document.getElementById('param-query')")
    field = b.js("(function () { const f = document.getElementById('param-query');"
                 " return [f.tagName, f.rows, f.value, f.classList.contains('code')]; })()")
    check(field == ["TEXTAREA", 6, "SELECT %s::int + 1\n  AS answer", True],
          "a query is written over lines in a field of lines (review of plan 22)", json.dumps(field))
    b.key("Escape", "Escape", 27)
    errors.fresh(b)


def _a_flow_by_mail(db, credential_id, name="Orders by mail"):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name=name)
    trigger = {"id": "t", "name": "Mail", "type": "emailTrigger", "type_version": 1, "position": [0, 0],
               "params": {"folder": "INBOX", "every": 5},
               "credentials": {"mailbox": credential_id} if credential_id else {}, "settings": {}}
    nothing = {"id": "n", "name": "Next", "type": "noOp", "type_version": 1, "position": [280, 0], "params": {},
               "credentials": {}, "settings": {}}
    flow = {"engine_version": 1, "settings": {}, "nodes": [trigger, nothing],
            "edges": [{"from": "t", "output": "main", "to": "n", "input": "main"}]}
    if not credential_id:  # unfinished: UAT only
        workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition=flow)
        return made.id
    workflow_versions.save(db, owner, made.id, target="production", base_version=1, definition=flow)
    workflows.switch(db, owner, made.id, production=True)
    return made.id


def _look_at_the_mailboxes(minutes_on):
    """A pass of the server's looks at its mailboxes, `minutes_on` minutes from now (the looks of the server
    itself run beside it: a mail runs once whoever claims its look)."""
    from datetime import timedelta

    from flowyard.config import load_settings
    from flowyard.db import Database
    from flowyard.files import DiskFileStore
    from flowyard.models import utcnow
    from flowyard.runs import mailboxes
    from tests._looks import one_round

    settings = load_settings()
    database = Database(settings.database_url)
    try:
        return one_round(mailboxes.poller(database, DiskFileStore(settings.data_dir / "files"), _secret_box()),
                         utcnow() + timedelta(minutes=minutes_on))
    finally:
        database.dispose()


def _mail_state(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import MailState

    state = db.scalar(select(MailState).where(MailState.workflow_id == workflow_id))
    return None if state is None else [state.uid_validity, state.last_uid]


def _mail_runs(db, workflow_id):
    from sqlalchemy import select

    from flowyard.models import Execution

    return [[run.status, run.trigger_type, run.start_items[0]["json"]["subject"]]
            for run in db.scalars(select(Execution).where(Execution.workflow_id == workflow_id).order_by(Execution.id))]


def a_mailbox_starts_a_workflow(b):
    """Plan 23, Task 5: a mailbox's credential made on its page, the window of Email received, and a mail that
    arrives running the workflow once (the first look only remembers where the mailbox is)."""
    import time
    from email.message import EmailMessage

    from tests.fakes import imap

    box = imap.Mailbox()
    box.folders["INBOX"].add(b"Subject: old\r\n\r\nold\r\n")
    server, port = imap.start(box)
    try:
        b.viewport(WIDE, HEIGHT)
        b.goto(base + "/credentials")
        loaded(b, "!!document.querySelector('.page-actions [data-dialog=new]')")
        press(b, ".page-actions [data-dialog=new]")
        modal(b, "new")
        choose(b, "field-type", "imap")
        shown = b.js("[...document.querySelectorAll('#new [data-value-of]')].filter(e => !e.hidden)"
                     ".map(e => (e.querySelector('input, textarea, select') || {}).name)")
        fill(b, "#field-name", "Orders mailbox")
        fill(b, "#field-production_host", "127.0.0.1")
        fill(b, "#field-production_port", str(port))
        choose(b, "field-production_security-imap", "none")
        fill(b, "#field-production_user", imap.USER)
        fill(b, "#field-production_password", imap.PASSWORD)  # the test server's own, nothing real
        tick_whole_project(b)  # for the whole project, as credentials were before plan 24
        press(b, "#new form[action='/credentials'] button[type=submit]")
        loaded(b, "location.pathname.startsWith('/credentials/')")
        page = text(b)
        check(shown == ["production_host", "production_port", "production_security", "production_user",
                        "production_password", "uat_host", "uat_port", "uat_security", "uat_user", "uat_password"]
              and "host, password, port, security, user" in page,
              "New credential of a mailbox (IMAP) shows its own fields (plan 23)", json.dumps([shown, page[:200]]))
        credential_id = int(b.js("location.pathname").rsplit("/", 1)[1])
        flow = _in_the_database(lambda db: _a_flow_by_mail(db, credential_id))
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
        loaded(b, "!!document.getElementById('param-folder')")
        window = b.js("['folder', 'every', 'after', 'move_to', 'attachments'].map(name => { const f = document"
                      ".querySelector(`[data-param=${name}] input, [data-param=${name}] select`) || {};"
                      " return [f.type || null, f.type === 'checkbox' ? f.checked : f.value]; })")
        _both_themes_and_a_phone(b, "email-trigger-window")
        # Changes list a step's credential taken away, by its name (TODO, 3. 12.); then it is chosen again
        choose_credential = ("(value) => { const s = document.getElementById('credential-mailbox'); s.value = value; "
                             "s.dispatchEvent(new Event('change', {bubbles: true})); }")
        b.js(f"({choose_credential})('')")
        b.key("Escape", "Escape", 27)
        press(b, "[data-changes]")
        loaded(b, "!!document.querySelector('[data-changed-credential]')")
        loaded(b, "!document.querySelector('[data-changed-credential]').textContent.includes('id ')")
        credential_changed = b.js("document.querySelector('[data-changed-credential]').textContent.trim()")
        press(b, "aside.changes .store-head button")
        open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
        loaded(b, "!!document.getElementById('credential-mailbox')")
        b.js(f"({choose_credential})('{credential_id}')")
        check(credential_changed == "Schránka: Orders mailbox → —",
              "Changes list a step's credential taken away, by its name (TODO, 3. 12.)", credential_changed)
        b.key("Escape", "Escape", 27)
        unfinished = _in_the_database(lambda db: _a_flow_by_mail(db, None, name="Unfinished mail"))
        b.goto(base + f"/workflows/{unfinished}/editor")
        loaded(b, f"{STEPS} === 2")
        save_to(b, "uat")
        loaded(b, f"{STATUS}.includes('2')")  # saved as version 2, with its warnings
        open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
        loaded(b, "!!document.querySelector('[data-credential-slot=mailbox]')")
        said = b.js("[...document.querySelectorAll('[data-credential-slot=mailbox] .settings-problem')]"
                    ".map(e => e.textContent.trim())")
        b.key("Escape", "Escape", 27)
        check(said == ["Vyber přihlašovací údaj schránky."],
              "a trigger without its mailbox says so under the choice of credential (review of plan 23)",
              json.dumps(said, ensure_ascii=False))
        check(window == [["text", "INBOX"], ["number", "5"], ["select-one", "read"], ["text", ""], ["checkbox", True]],
              "the window of Email received has its folder, how often, what then and attachments, a value the "
              "definition left out at its default (plan 23)",
              json.dumps(window))
        _look_at_the_mailboxes(0)  # the first look: where the mailbox is (or the server's own did it)
        # the step's window shows that look (TODO, 3. 12.)
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 2")
        open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
        shown_look = until(b, "!!document.querySelector('[data-mail-look=production]')", timeout=10)
        look_text = b.js("(document.querySelector('[data-mail-look=production]') || {}).textContent || ''").strip()
        _both_themes_and_a_phone(b, "email-trigger-looks")
        b.key("Escape", "Escape", 27)
        check(shown_look and "Díval se" in look_text,
              "the window of Email received shows its last look at the mailbox (TODO, 3. 12.)", look_text)
        deadline = time.monotonic() + 30
        while _in_the_database(lambda db: _mail_state(db, flow)) in (None, [None, None]) and time.monotonic() < deadline:
            time.sleep(0.5)
        message = EmailMessage()
        message["From"] = "shop@example.com"
        message["Subject"] = "Order 42"
        message.set_content("Please send it.")
        box.folders["INBOX"].add(message.as_bytes())
        queued = _look_at_the_mailboxes(6) + _look_at_the_mailboxes(7)  # its time; a second look runs it no more
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and any(
                status in ("queued", "running") for status, *_rest in _in_the_database(lambda db: _mail_runs(db, flow))):
            time.sleep(0.5)
        ran = _in_the_database(lambda db: _mail_runs(db, flow))
        check(len(queued) == 1 and ran == [["success", "emailTrigger", "Order 42"]]
              and "\\Seen" in box.folders["INBOX"].mails[-1][1] and box.folders["INBOX"].mails[0][1] == set(),
              "a mail that arrives runs the workflow once and is marked read, the old one is left (plan 23)",
              json.dumps([queued, ran, [sorted(one[1]) for one in box.folders["INBOX"].mails]]))
    finally:
        server.shutdown()
        server.server_close()
    errors.fresh(b)


def _a_flow_on_days(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="On chosen days")
    plan = {"id": "p", "name": "Plan", "type": "scheduleTrigger", "type_version": 1, "position": [0, 0],
            "params": {"mode": "at", "at": "08:00", "days": "custom", "custom_days": "wed, mon"},
            "credentials": {}, "settings": {}}
    nothing = {"id": "n", "name": "Next", "type": "noOp", "type_version": 1, "position": [280, 0], "params": {},
               "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [plan, nothing],
        "edges": [{"from": "p", "output": "main", "to": "n", "input": "main"}]})
    return made.id


def the_mail_server_of_the_instance(b):
    """Settings → Email (the owner, 3. 12.): the instance's own mail server, saved with its password never shown,
    in both themes and on a phone."""
    b.goto(base + "/settings?section=email")
    loaded(b, "!!document.getElementById('field-host')")
    fill(b, "#field-host", "mail.example.com")
    fill(b, "#field-user", "robot")
    fill(b, "#field-password", "walk-mail-password")
    fill(b, "#field-sender", "flowyard@example.com")
    submitted(b, "form[action='/settings/email'] button[type=submit]")
    said = toast_text(b)
    page = b.js("document.documentElement.outerHTML")
    _both_themes_and_a_phone(b, "settings-email")
    check(said == "Poštovní server je uložený." and "walk-mail-password" not in page
          and b.js("document.getElementById('field-host').value") == "mail.example.com"
          and b.js("!!document.querySelector(\"form[action='/settings/email/test']\")"),
          "Settings → Email keeps the mail server, never shows its password, and offers a test email (the owner, 3. 12.)",
          said)
    errors.fresh(b)


FORM_FIELDS = [{"kind": "text", "label": "Your name", "name": "name", "required": True, "hint": "As on the invoice",
                "options": []},
               {"kind": "choice", "label": "Model", "name": "model", "required": False, "hint": "",
                "options": ["ThinkPad", "Mac"]}]


def _a_form(db, path, auth="none"):
    """A workflow of a Form start and a Form ending, in production and on (plan 29)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name=f"Form {path}")
    start = {"id": "f", "name": "Form", "type": "formTrigger", "type_version": 1, "position": [0, 0],
             "params": {"path": path, "title": "Order a laptop", "description": "We answer within a day.",
                        "fields": FORM_FIELDS, "auth": auth}, "credentials": {}, "settings": {}}
    ending = {"id": "e", "name": "Thanks", "type": "formEnding", "type_version": 1, "position": [280, 0],
              "params": {"mode": "page", "title": "Thank you, {{ json.name }}",
                         "text": "Your {{ json.model }} is on its way.\nWe write within a day."},
              "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="production", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, ending],
        "edges": [{"from": "f", "output": "main", "to": "e", "input": "main"}]})
    workflows.switch(db, owner, made.id, production=True)
    if auth == "password":
        from flowyard.runs import form_logins

        form_logins.put(db, owner, made.id, "f", "orders", "walk-form-pass-1", ip=None)
    return made.id


def _runs_of(db, workflow_id):
    from sqlalchemy import func, select

    from flowyard.models import Execution

    return db.scalar(select(func.count()).select_from(Execution).where(Execution.workflow_id == workflow_id))


def web_forms(b):
    """Plan 29, Task 6: a form's step window; the form filled in by a stranger: refused, sent, waited for, Form
    ending's page and Start again, a reload that sends nothing; a name and password; Flowyard's users only."""
    flow = _in_the_database(lambda db: _a_form(db, "w-orders"))
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('[data-form-fields]')")
    window = b.js("[document.querySelectorAll('[data-form-field]').length,"
                  " !!document.querySelector('[data-open=production]')]")
    _both_themes_and_a_phone(b, "form-start-window")
    b.key("Escape", "Escape", 27)
    check(window == [2, True], "Form start's window has its fields as rows and its addresses with Open (plan 29)",
          json.dumps(window))

    other = _fresh_browser()
    other.goto(base + "/form/w-orders")
    loaded(other, "!!document.querySelector('form[action=\"/form/w-orders\"]')")
    _both_themes_and_a_phone(other, "form-page")
    # the browser refuses an empty required field itself; the server checks too (a browser that does not)
    other.js("document.querySelector('form[action=\"/form/w-orders\"]').noValidate = true")
    submitted(other, "form[action='/form/w-orders'] button[type=submit]")
    refused = other.js("[...document.querySelectorAll('.field-error')].map(e => e.textContent.trim())")
    fill(other, "#field-form-name", "Ada")
    other.js("document.getElementById('field-form-model').value = 'Mac'")
    submitted(other, "form[action='/form/w-orders'] button[type=submit]")
    waited = until(other, "document.querySelector('[data-form-state]')?.dataset.formState === 'ending'", timeout=30)
    ending = other.js("document.querySelector('main').innerText")
    _both_themes_and_a_phone(other, "form-ending")
    for _ in range(2):
        other.goto(other.js("location.href"))
        loaded(other)
    sent_once = _in_the_database(lambda db: _runs_of(db, flow))
    press(other, "main a.btn.primary")
    loaded(other, "location.pathname === '/form/w-orders'")
    again = other.js("!!document.querySelector('#field-form-name') && document.querySelector('#field-form-name').value === ''")
    check(refused == ["Vyplň tohle."] and waited and "Thank you, Ada" in ending and "Your Mac is on its way." in ending
          and sent_once == 1 and again,
          "a form filled in by a stranger: refused empty, sent, its ending page, a reload sends nothing, Start again "
          "(plan 29)", json.dumps([refused, waited, ending[:200], sent_once, again], ensure_ascii=False))

    _in_the_database(lambda db: _a_form(db, "w-secret", auth="password"))
    other.goto(base + "/form/w-secret")
    loaded(other, "!!document.querySelector('input[name=form_step]')")
    _both_themes_and_a_phone(other, "form-sign-in")
    fill(other, "#field-username", "orders")
    fill(other, "#field-password", "not-the-password")
    submitted(other, "main form button[type=submit]")
    still = other.js("!!document.querySelector('input[name=form_step]')")
    fill(other, "#field-username", "orders")
    fill(other, "#field-password", "walk-form-pass-1")
    submitted(other, "main form button[type=submit]")
    inside = other.js("!!document.querySelector('#field-form-name')")
    check(still and inside, "a form's name and password: a wrong one asks again, the right one lets in (plan 29)",
          json.dumps([still, inside]))

    _in_the_database(lambda db: _a_form(db, "w-staff", auth="users"))
    stranger = _fresh_browser()
    stranger.goto(base + "/form/w-staff")
    loaded(stranger, "location.pathname === '/login'")
    check(stranger.js("location.search") == "?next=%2Fform%2Fw-staff",
          "a form for Flowyard's users sends a stranger to sign-in and back (plan 29)", stranger.js("location.search"))
    errors.fresh(b)
    errors.fresh(other)
    errors.fresh(stranger)


def _a_switch(db):
    """A Switch, a Sort and a PostgreSQL step saved as an editor of 1.1.0 sent them (version 1: a count of cases,
    fixed boxes, a JSON list); the save converts them (plan 66)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Sorted by kind")

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("m", "manualTrigger", "Start", {}, 0),
             step("s", "switch", "Kind", {"value": "{{ json.kind }}", "case3": "c"}, 280),
             step("n", "noOp", "Third", {}, 600, 0),
             step("o", "sort", "Sort", {"field1": "total", "direction1": "desc", "field2": "name"}, 280, 260),
             step("q", "postgres", "Query", {"query": "SELECT %s", "parameters": [41]}, 600, 260)]
    edges = [{"from": "m", "output": "main", "to": "s", "input": "main"},
             {"from": "s", "output": "3", "to": "n", "input": "main"},
             {"from": "m", "output": "main", "to": "o", "input": "main"}]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def switch_with_its_cases(b):
    """Plan 53, plan 66 (the owner, 8. 12.: rows instead of fixed boxes): a Switch of 1.1.0 keeps its four cases and
    Other; cases added draw their outputs; the second removed, the third keeps its output and its connection; Sort's
    two fields are rows, moved; PostgreSQL's parameters are rows, its number kept as an expression."""
    flow = _in_the_database(_a_switch)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 5")
    outs = "document.querySelectorAll('.editor-canvas [data-step=s] .step-out').length"
    edges = "document.querySelectorAll('.editor-canvas .vue-flow__edge').length"
    before = [b.js(outs), b.js(edges)]
    names = ("[...document.querySelectorAll('.editor-canvas [data-step=s] .step-out-label')]"
             ".map((label) => label.textContent.trim())")
    named = b.js(names)  # case 3's text names its output, the empty ones their numbers (the owner, 9. 12.)
    open_step(b, ".editor-canvas [data-step=s]")
    loaded(b, "!!document.querySelector('[data-rows=cases]')")
    choose_labels = ("(() => {{ const s = document.querySelector('#param-labels'); s.value = '{}';"
                     " s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    b.js(choose_labels.format("number"))
    numbered = until(b, f"{names}.join() === '1,2,3,4,Jinak'", timeout=5)
    b.js(choose_labels.format("value"))
    loaded(b, f"{names}.includes('c')")
    # a condition for each case (plan 76): case 1 does not contain x, its output named so
    b.js("(() => { const s = document.querySelector(\"[data-rows=cases] [data-row='1'] select[data-cell=operator]\");"
         " s.value = 'not_contains'; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    _typed(b, "[data-rows=cases] [data-row='1'] input[data-cell=value]", "x", "change")
    conditioned = until(b, f"{names}.includes('neobsahuje x')", timeout=5)
    # Other turned off (plan 74): its output gone from the step; on again, back
    other = "document.querySelector('[data-param=other] input[type=checkbox]')"
    b.js(f"{other}.click()")
    without_other = until(b, f"{outs} === 4 && !{names}.includes('Jinak')", timeout=5)
    b.js(f"{other}.click()")
    loaded(b, f"{outs} === 5 && {names}.includes('Jinak')")
    ids = "[...document.querySelectorAll('[data-rows=cases] [data-row]')].map((row) => row.dataset.row)"
    press(b, "[data-rows=cases] [data-rows-add]")
    press(b, "[data-rows=cases] [data-rows-add]")
    grown = until(b, f"{outs} === 7", timeout=5)
    added = b.js(ids)
    press(b, "[data-rows=cases] [data-row='2'] [data-row-remove]")
    loaded(b, f"{outs} === 6")
    # the focus on the × of the case that took the removed one's place (review of plans 64-67)
    focus_after_remove = b.js("document.activeElement?.closest('[data-row]')?.dataset.row")
    _both_themes_and_a_phone(b, "switch-rows")
    after = [b.js(ids), steady(b, edges)]  # the canvas draws its connections again after the phone's width (13. 12.)
    for count in range(7, 12):  # ten cases and Other: the step as tall as its outputs (the owner, 9. 12.)
        press(b, "[data-rows=cases] [data-rows-add]")
        if not until(b, f"{outs} === {count}", timeout=4):  # a press lost on a busy machine (the walk of 1.2.0)
            press(b, "[data-rows=cases] [data-rows-add]")
            loaded(b, f"{outs} === {count}")
    _escape_window(b)
    time.sleep(0.4)  # the step measured anew
    tall = b.js("""(() => {
      const step = document.querySelector('.editor-canvas [data-step=s]');
      const zoom = new DOMMatrix(getComputedStyle(document.querySelector('.editor-canvas .vue-flow__viewport'))
        .transform).a;
      const dots = [...step.querySelectorAll('.step-out-dot')].map((dot) => {
        const r = dot.getBoundingClientRect(); return r.y + r.height / 2; });
      const labels = [...step.querySelectorAll('.step-out-label')].map((label) => label.getBoundingClientRect());
      const box = step.getBoundingClientRect();
      return [dots.length, Math.min(...dots.slice(1).map((y, i) => y - dots[i])) / zoom,
              labels.slice(1).some((r, i) => r.top < labels[i].bottom - 0.5),
              dots.every((y) => y > box.top && y < box.bottom)]; })()""")
    shoot(b, "switch-ten-cases")
    open_step(b, ".editor-canvas [data-step=o]")
    loaded(b, "!!document.querySelector('[data-rows=order]')")
    cells = "[...document.querySelectorAll('[data-rows=order] input[data-cell=field]')].map((cell) => cell.value)"
    sort_before = b.js(cells)
    press(b, "[data-rows=order] [data-row='1'] [data-row-up]")
    loaded(b, f"{cells}.join() === 'name,total'")
    # moved to the top: the focus on its Down (its Up is disabled), never lost to the page
    focus_after_move = b.js("!!document.activeElement?.matches(\"[data-row-at='0'] [data-row-down]\")")
    _escape_window(b)
    open_step(b, ".editor-canvas [data-step=q]")
    loaded(b, "!!document.querySelector('[data-rows=parameters]')")
    parameter = b.js("[...document.querySelectorAll('[data-rows=parameters] input[data-cell=value]')].map((cell) => cell.value)")
    _escape_window(b)
    check(before == [5, 3] and grown and added == ["1", "2", "3", "4", "5", "6"]
          and after[0] == ["1", "3", "4", "5", "6"] and after[1] == 3  # the third case's connection kept
          and sort_before == ["total", "name"] and parameter == ["{{ 41 }}"]
          and focus_after_remove == "3" and focus_after_move
          and tall[0] == 11 and tall[1] >= 19 and not tall[2] and tall[3]
          and named == ["1", "2", "c", "4", "Jinak"] and numbered and without_other and conditioned,
          "a Switch of 1.1.0 keeps its cases; cases added draw their outputs, the second removed leaves the third its "
          "output and connection, ten cases make the step as tall as its outputs, their labels apart, a case's text "
          "names its output unless the step says numbers, Other turns off; Sort's fields "
          "are rows that move; PostgreSQL's parameters rows (plans 53, 66; the owner, 9. 12.)",
          json.dumps([before, grown, added, after, sort_before, parameter, focus_after_remove, focus_after_move, tall,
                      named, numbered, without_other, conditioned]))
    errors.fresh(b)


def _rest_on(b, selector):
    """The pointer rests on a link: Chromium fetches its page ahead (speculation rules, "moderate")."""
    x, y = b.js(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                " return [r.x + r.width / 2, r.y + r.height / 2]; })()")
    b.mouse("mouseMoved", x, y)
    time.sleep(0.8)


def pages_open_at_once(b):
    """The owner, 6. 12. (no blink between pages): a page whose link the pointer rested on comes prepared ahead (here
    fetched: DevTools turns prerendering off, a browser of a person prerenders it), and a change in between (the
    panel folded in place) clears it, so the page shown is the new one."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    loaded(b, "!!document.querySelector('.sidebar-toggle')")
    _rest_on(b, ".sidebar a[href='/insights']")
    press(b, ".sidebar a[href='/insights']")
    loaded(b, "location.pathname === '/insights'")
    ahead = b.js("performance.getEntriesByType('navigation')[0].deliveryType")
    _rest_on(b, ".sidebar a[href='/account']")
    press(b, ".sidebar-toggle")  # a change: what was fetched ahead goes (Clear-Site-Data)
    loaded(b, "document.body.classList.contains('sidebar-folded')")
    press(b, ".sidebar a[href='/account']")
    loaded(b, "location.pathname === '/account'")
    fresh = b.js("[performance.getEntriesByType('navigation')[0].deliveryType,"
                 " document.body.classList.contains('sidebar-folded')]")
    press(b, ".sidebar-toggle")
    loaded(b, "!document.body.classList.contains('sidebar-folded')")
    check(ahead == "navigational-prefetch" and fresh == ["", True],
          "a page the pointer rested on comes prepared ahead, and a change in between clears it (the owner, 6. 12.)",
          json.dumps([ahead, fresh]))


def _a_call_without_its_address(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Unfinished call")
    start = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
             "credentials": {}, "settings": {}}
    call = {"id": "h", "name": "Call", "type": "httpRequest", "type_version": 1, "position": [280, 0],
            "params": {"method": "GET", "url": ""}, "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, call],
        "edges": [{"from": "m", "output": "main", "to": "h", "input": "main"}]})
    return made.id


def _a_call_with_its_address(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Orders to the shop")
    start = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
             "credentials": {}, "settings": {}}
    call = {"id": "h", "name": "Call", "type": "httpRequest", "type_version": 1, "position": [280, 0],
            "params": {"method": "GET", "url": "https://shop.internal.example/orders"}, "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, call],
        "edges": [{"from": "m", "output": "main", "to": "h", "input": "main"}]})
    return made.id


def a_workflow_exported_and_imported(b):
    """Plan 58 (the owner, 6. 12.): a workflow's page exports it (only the structure by default: no address in the
    file); the overview imports the file, the editor opens on the new workflow with what it misses marked."""
    flow = _in_the_database(_a_call_with_its_address)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}")
    loaded(b, "!!document.querySelector('[data-dialog=export]')")
    look_dialog(b, "[data-dialog=export]", "export", "the dialog Export the workflow", "workflow-export", b.js("document.documentElement.dataset.theme"), WIDE)
    content = b.js(f"fetch('/workflows/{flow}/export?structure_only=1').then((answer) => answer.text())")
    b.goto(base + "/")
    loaded(b, "!!document.querySelector('[data-dialog=import]')")
    press(b, "[data-dialog=import]")
    modal(b, "import")
    b.js("(() => { const data = new DataTransfer(); data.items.add(new File([" + json.dumps(content) + "], "
         "'orders.flowyard-workflow.json', {type: 'application/json'}));"
         " document.getElementById('field-import-file').files = data.files; })()")
    look(b, "the dialog Import a workflow", "workflow-import", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "#import form[action='/workflows/import'] button[type=submit]")  # not the cross (method=dialog)
    loaded(b, "location.pathname.endsWith('/editor')")
    loaded(b, f"{STEPS} === 2")
    marked = until(b, "!!document.querySelector('.editor-canvas .step-unfinished[data-step=h]')", timeout=10)
    check("shop.internal.example" not in content and marked and b.js("location.pathname") != f"/workflows/{flow}/editor",
          "a workflow exported (only the structure, no address) and imported opens in the editor with what it misses "
          "marked (plan 58)", json.dumps([len(content), marked, b.js("location.pathname")]))
    # the same file's steps put into the open workflow (plan 78): beside the others, chosen, Export takes them
    b.js("(() => { const data = new DataTransfer(); data.items.add(new File([" + json.dumps(content) + "], "
         "'steps.json', {type: 'application/json'})); const input = document.querySelector('[data-import-steps-file]');"
         " input.files = data.files; input.dispatchEvent(new Event('change', {bubbles: true})); })()")
    put_in = until(b, f"{STEPS} === 4", timeout=10)
    said = b.js("document.querySelector('.editor-status').textContent.trim()")
    # under the workflow's steps, never over them (the owner, 11. 12.): the chosen ones (put in) below the others
    under = until(b, "(() => { const steps = [...document.querySelectorAll('.editor-canvas .vue-flow__node')]"
                     ".filter((one) => !one.querySelector('.note-card'));"
                     " const put = steps.filter((one) => one.classList.contains('selected'));"
                     " const old = steps.filter((one) => !one.classList.contains('selected'));"
                     " return put.length === 2 && old.length === 2 && Math.min(...put.map((one) =>"
                     " one.getBoundingClientRect().top)) > Math.max(...old.map((one) =>"
                     " one.getBoundingClientRect().bottom)); })()", timeout=5)
    press(b, "[data-export-menu]")
    offered = until(b, "!!document.querySelector('[data-export=chosen-settings]')", timeout=5)
    press(b, "[data-export-menu]")
    check(put_in and ": 2." in said and offered and under,
          "a file's steps are put into the open workflow under its steps, and Export offers the chosen steps "
          "(plans 78, 80)", json.dumps([put_in, said, offered, under]))
    # steps exported from n8n (plan 79): converted, the one without a step here with a note saying what it was
    foreign = json.dumps({"nodes": [
        {"parameters": {"command": "echo hello"}, "type": "n8n-nodes-base.ssh", "typeVersion": 1, "position": [0, 0],
         "id": "a", "name": "Say hello"},
        {"parameters": {"region": "eu"}, "type": "n8n-nodes-base.somethingElse", "typeVersion": 1,
         "position": [200, 0], "id": "b", "name": "Something else"}],
        "connections": {"Say hello": {"main": [[{"node": "Something else", "type": "main", "index": 0}]]}}})
    b.js("(() => { const data = new DataTransfer(); data.items.add(new File([" + json.dumps(foreign) + "], "
         "'from-n8n.json', {type: 'application/json'})); const input = document.querySelector('[data-import-steps-file]');"
         " input.files = data.files; input.dispatchEvent(new Event('change', {bubbles: true})); })()")
    converted = until(b, "[...document.querySelectorAll('.editor-canvas .vue-flow__node')]"
                         ".some((step) => step.textContent.includes('Say hello'))", timeout=10)
    noted = until(b, "[...document.querySelectorAll('.editor-canvas .note, .editor-canvas [data-note]')]"
                     ".some((note) => note.textContent.includes('somethingElse'))", timeout=5)
    check(converted and noted, "steps exported from n8n are put in, the one without a step here noted (plan 79)",
          json.dumps([converted, noted, b.js(STEPS)]))


GREETER = {"format": 1, "id": "walk.greeter", "version": "1.0.0", "name": "Greeter", "icon": "custom",
           "description": "Greets whoever is named.", "fields": [{"name": "who", "label": "Who", "kind": "text"}],
           "operations": [{"name": "greet", "label": "Greet", "fields": ["who"],
                           "blocks": [{"use": "script", "name": "hello"}]}],
           "scripts": {"hello": "return { greeting: 'Hello ' + params.who };"}}


def _a_flow_greeting(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    from flowyard.custom_steps import registry

    registry.refresh(db)  # installed through the server: this process learns the step from the database
    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Greetings")
    start = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
             "credentials": {}, "settings": {}}
    greet = {"id": "g", "name": "Greeter", "type": "custom:walk.greeter@1.0.0", "type_version": 1, "position": [280, 0],
             "params": {"who": "Ada"}, "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, greet],
        "edges": [{"from": "m", "output": "main", "to": "g", "input": "main"}]})
    return made.id


def a_custom_step_installed_and_run(b):
    """Plan 59 (the owner, 6. 12.: custom steps people make and share): Settings → Custom steps reads a file and sums
    it up (where it may reach) before it is installed; the step is in the editor's panel of steps and runs."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/custom-steps")
    loaded(b, "!!document.querySelector('[data-dialog=import-step]')")
    press(b, "[data-dialog=import-step]")
    modal(b, "import-step")
    b.js("(() => { const data = new DataTransfer(); data.items.add(new File([" + json.dumps(json.dumps(GREETER)) + "], "
         "'greeter.flowyard-step.json', {type: 'application/json'}));"
         " document.getElementById('field-step-file').files = data.files; })()")
    press(b, "#import-step form[action='/custom-steps/import'] button[type=submit]")  # not the cross
    loaded(b, "!!document.querySelector('[data-pending-step]')")
    hosts = b.js("document.querySelector('[data-pending-hosts]').textContent.trim()")
    look(b, "a custom step summed up before it is installed", "custom-step-pending", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-install-step]")
    installed = until(b, "!!document.querySelector('[data-custom-step=\"walk.greeter\"]')", timeout=10)
    look(b, "Custom steps", "custom-steps", b.js("document.documentElement.dataset.theme"), WIDE)
    flow = _in_the_database(_a_flow_greeting)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    press(b, "[data-add-step]")
    listed = until(b, "[...document.querySelectorAll('.store [data-step-type]')].some(e => e.dataset.stepType === "
                      "'custom:walk.greeter@1.0.0')", timeout=5)
    b.key("Escape", "Escape", 27)
    press(b, "[data-run-button]")
    ran = until(b, "!!document.querySelector('.editor-canvas [data-step=g][data-run-status=success]')", timeout=20)
    check(hosts and installed and listed and ran, "a custom step is summed up, installed, listed in the editor and runs "
          "(plan 59)", json.dumps([hosts, installed, listed, ran], ensure_ascii=False))


def _typed(b, selector, value, event="input"):
    """A value typed into a field of the Vue app (the maker): set, then the event the app listens to."""
    b.js(f"(() => {{ const field = document.querySelector({json.dumps(selector)}); field.value = {json.dumps(value)};"
         f" field.dispatchEvent(new Event({json.dumps(event)})); }})()")


def _saved(b):
    return until(b, "(document.querySelector('[data-maker-state]') || {}).className?.includes('maker-state-kept')",
                 timeout=10)


def _new_step(b, start="empty", example=None, text=None):
    """New step in Custom steps (plan 61: a dialog, how to start): empty, from an example, or a pasted file."""
    loaded(b, "!!document.querySelector('[data-dialog=new-step]')")
    press(b, "[data-dialog=new-step]")
    modal(b, "new-step")
    b.js(f"document.querySelector('#new-step input[name=start][value={start}]').click()")
    if example:
        b.js(f"document.querySelector('#field-new-example').value = {json.dumps(example)}")
    if text is not None:
        b.js(f"document.querySelector('#field-new-text').value = {json.dumps(text)}")
    press(b, "#new-step [data-new-step]")
    loaded(b, "!!document.querySelector('[data-maker-tab=what]')")


def a_custom_step_led_through_its_stages(b):
    """Plan 61 (the owner, 7. 12.: nobody knows yet what is where): a step from an example is made in five stages,
    each saying first what it is for; Continue goes on and reads the stage's heading; a missing label is counted on
    its stage and listed in it, and goes when typed; the step's window beside them shows the operation's fields;
    Connect lists the hosts by protocol and the sign-in with the fields a person fills in."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/custom-steps")
    _new_step(b, "example", example="cloudflare")
    staged = b.js("[...document.querySelectorAll('[data-maker-tab]')].map((one) => one.dataset.makerTab).join(',')")
    intro = b.js("(document.querySelector('[data-maker-intro]') || {}).textContent || ''")
    press(b, "[data-maker-continue]")
    went = until(b, "document.querySelector('[aria-selected=true]')?.dataset.makerTab === 'fields'"
                    " && document.activeElement?.id === 'maker-stage-title'", timeout=5)
    _typed(b, "#field-label-0", "")
    counted = until(b, "document.querySelector('[data-maker-tab=fields] [data-maker-stage-count]')"
                       " && document.querySelectorAll('[data-maker-stage-problems] li').length === 1", timeout=10)
    _typed(b, "#field-label-0", "Zone ID")
    cleared = until(b, "!document.querySelector('[data-maker-stage-count]')", timeout=10)
    _typed(b, "#maker-window-operation", "purge", "change")
    windowed = until(b, "!!document.querySelector('[data-maker-window-field=zone]')", timeout=5)
    look(b, "the maker's stage Fields with the step's window", "maker-stages", b.js("document.documentElement.dataset.theme"),
         WIDE)
    press(b, "[data-maker-tab=connect]")
    connect = until(b, "document.querySelector('#maker-hosts-http')?.value.includes('api.cloudflare.com')"
                       " && document.querySelector('[data-maker-kind=bearer] input').checked"
                       " && !!document.querySelector('[data-maker-kind=akamai]')", timeout=5)
    check(staged == "what,fields,connect,does,try" and "Cloudflare" in intro and went and counted and cleared
          and windowed and connect, "the maker leads in five stages: each says what it is for, Continue goes on, a "
          "stage counts and lists what it lacks, the step's window beside it, Connect by protocol (plan 61)",
          json.dumps([staged, intro[:80], went, counted, cleared, windowed, connect]))


def the_guide_and_a_pasted_step(b):
    """Plan 61: the guide says what a step's file holds, copies the prompt for an AI and gives the JSON Schema; the
    file an AI wrote, pasted into New step, becomes a draft whose stages say what it still lacks; an SMB block makes
    Connect ask for SMB hosts and an SMB credential."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/custom-steps")
    press(b, "[data-guide-link]")
    loaded(b, "!!document.querySelector('#ai-prompt')")
    look(b, "the guide of custom steps", "custom-steps-guide", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-copy=ai-prompt]")
    copied = until(b, "!!(document.querySelector('[data-copy-status]') || {}).textContent", timeout=5)
    schema = b.js("fetch('/custom-steps/schema.json').then((r) => r.json()).then((s) => s.title)")
    b.goto(base + "/custom-steps")
    pasted = json.dumps({"format": 1, "id": "ai.files", "version": "1.0.0", "name": "Files from an AI",
                         "operations": [{"name": "list", "label": "List", "blocks": []}]})
    _new_step(b, "paste", text=pasted)
    lacks = until(b, "!!document.querySelector('[data-maker-tab=does] [data-maker-stage-count]')", timeout=10)
    press(b, "[data-maker-tab=does]")
    _typed(b, "#op-add-0", "smb", "change")
    press(b, "[data-maker-add-block]")
    press(b, "[data-maker-tab=connect]")
    smb = until(b, "!!document.querySelector('[data-maker-hosts-for=smb]')"
                   " && !!document.querySelector('[data-maker-kind=smb]')"
                   " && !document.querySelector('[data-maker-kind=bearer]')", timeout=5)
    look(b, "Connect with an SMB block", "maker-connect-smb", b.js("document.documentElement.dataset.theme"), WIDE)
    check(copied and schema == "A custom step of Flowyard" and lacks and smb, "the guide copies the prompt for an AI "
          "and gives the schema; a pasted file becomes a draft whose stage says what it lacks; an SMB block asks for "
          "SMB hosts and an SMB credential (plan 61)", json.dumps([copied, schema, lacks, smb]))


def a_custom_step_made_tried_and_installed(b):
    """Plan 60 (the owner, 7. 12.): Custom steps is a section of its own; New step opens the maker; a field, an
    operation with a script and Try make items; Install lists it. Edit makes the next version, whose install switches
    no workflow: the editor of one that uses the older offers Update and marks the step; the section lists the
    workflow under its version. On a phone the maker's tabs and Try work."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/custom-steps")
    _new_step(b)
    _typed(b, "#maker-name", "Maker walk")
    _typed(b, "#maker-id", "walk.maker")
    press(b, "[data-maker-tab=fields]")
    press(b, "[data-maker-add-field]")
    press(b, "[data-maker-tab=does]")
    _typed(b, "#op-add-0", "script", "change")
    press(b, "[data-maker-add-block]")
    _typed(b, "#script-code-script_1", "return { hello: params.field_1 };")
    ready = _saved(b) and until(b, "!document.querySelector('[data-maker-problems]')", timeout=10)
    look(b, "the maker of a custom step: Operations", "maker-operations", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-maker-tab=fields]")
    press(b, "[data-maker-preview]")
    previewed = until(b, "!!document.querySelector('[data-maker-preview-window] .settings-window')", timeout=10)
    b.js("document.querySelector('[data-maker-preview-window] .settings-backdrop')?.click()")
    press(b, "[data-maker-tab=try]")
    loaded(b, "!!document.querySelector('#try-field_1')")
    _typed(b, "#try-field_1", "Ada", "change")
    press(b, "[data-maker-run-once]")
    tried = until(b, "(document.querySelector('[data-maker-items]') || {}).textContent?.includes('Ada')", timeout=20)
    look(b, "Try in the maker", "maker-try", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-maker-install]")
    loaded(b, "document.querySelector('[data-maker-summary]').open")
    press(b, "[data-maker-install-now]")
    installed = until(b, "location.pathname === '/custom-steps'"
                         " && !!document.querySelector('[data-custom-step=\"walk.maker\"]')", timeout=10)
    check(ready and previewed and tried and installed, "Custom steps: New step, a field, a script, the step's window, "
          "Try and Install (plan 60)", json.dumps([ready, previewed, tried, installed]))
    # Edit of the greeter of plan 59 (a workflow uses its 1.0.0): the next version, installed beside it
    press(b, "tr[data-custom-step='walk.greeter'] [data-edit-step]")
    loaded(b, "!!document.querySelector('[data-maker-tab=what]')")
    edited = until(b, "(document.querySelector('.maker-head .subtitle') || {}).textContent?.includes('1.0.1')", timeout=10)
    press(b, "[data-maker-install]")
    loaded(b, "document.querySelector('[data-maker-summary]').open")
    press(b, "[data-maker-install-now]")
    loaded(b, "location.pathname === '/custom-steps'")
    flow = _in_the_database(lambda db: db.scalar(select_workflow_id("Greetings")))
    listed = b.js(f"!!document.querySelector('[data-used-by] a[href=\"/workflows/{flow}\"]')")
    look(b, "Custom steps with their versions", "custom-steps-versions", b.js("document.documentElement.dataset.theme"), WIDE)
    b.goto(base + f"/workflows/{flow}/editor")
    offered = until(b, "!!document.querySelector('[data-custom-update]')", timeout=10)
    press(b, "[data-custom-update-now]")
    marked = until(b, "!!document.querySelector('.editor-canvas .vue-flow__node[data-id=g] .step-badge')", timeout=5)
    b.key("z", "KeyZ", 90, modifiers=2)  # taken back: the workflow stays on 1.0.0 for the rest of the walk
    b.goto(base + f"/workflows/{flow}/editor?version=2")  # the one it was saved with; 1 is the empty one it was made as
    loaded(b, f"!!document.querySelector('[data-viewing]') && {STEPS} > 0")
    older = b.js("!document.querySelector('[data-custom-update]')")
    check(edited and listed and offered and marked and older, "Edit makes the next version; installing it switches no "
          "workflow: the section lists the workflow under its version, its editor offers Update and marks the step (plan "
          "60), an older version opened read-only offers none (audit of 24. 12.)",
          json.dumps([edited, listed, offered, marked, older]))
    b.phone(400, 800)
    try:
        b.goto(base + "/custom-steps")
        _new_step(b)
        press(b, "[data-maker-tab=try]")
        phone = until(b, "!!document.querySelector('[data-maker-try]')"
                         " && document.documentElement.scrollWidth <= window.innerWidth + 1", timeout=5)
        look(b, "the maker on a phone", "maker-phone", b.js("document.documentElement.dataset.theme"), 400)
    finally:
        b.desktop(WIDE, HEIGHT)
    check(phone, "on a phone the maker's tabs and Try fit the screen (plan 60)", json.dumps(phone))


def select_workflow_id(name):
    from sqlalchemy import select

    from flowyard.models import Workflow

    return select(Workflow.id).where(Workflow.name == name, Workflow.deleted_at.is_(None))


def unfinished_steps_marked(b):
    """Plan 57 (the owner, 6. 12.): a step that misses something is marked as the workflow is built: a dashed
    outline and what it misses under its name; the bar counts them and shows the next; filling it unmarks it."""
    flow = _in_the_database(_a_call_without_its_address)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    marked = until(b, "!!document.querySelector('.editor-canvas .step-unfinished[data-step=h]')", timeout=10)
    said = b.js("(document.querySelector('[data-missing=h]') || {}).textContent || ''")
    look(b, "a step that misses something", "editor-unfinished", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-unfinished]")
    shown = until(b, "!!document.querySelector('.editor-canvas .vue-flow__node.selected [data-step=h]')", timeout=5)
    time.sleep(0.6)  # the canvas moves the step into view (200 ms): a click on its way may miss
    open_step(b, ".editor-canvas [data-step=h]")
    loaded(b, "!!document.querySelector('.settings-window #param-url')")
    in_view_click(b, "#param-url")
    b.type_text("https://example.com/orders")
    window_text(b)
    b.key("Escape", "Escape", 27)
    cleared = until(b, "!document.querySelector('.editor-canvas .step-unfinished') && "
                       "!document.querySelector('[data-unfinished]')", timeout=10)
    check(marked and "URL" in said and shown and cleared,
          "a step without its URL is marked with what it misses, the bar shows it, and filling it unmarks it (plan 57)",
          json.dumps([marked, said, shown, cleared], ensure_ascii=False))


def pins_typed_and_kept(b):
    """Plan 53 (the owner, 5. 12. night): data typed by hand pin a step; the pin is the workflow's, kept on the
    server, so a reload of the editor still shows it; one click on the canvas's label unpins it for good."""
    flow = _in_the_database(_a_flow_on_days)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas [data-step=n]")
    loaded(b, "!!document.querySelector('.settings-window [data-pin-type]')")
    press(b, ".settings-window [data-pin-type]")
    loaded(b, "!!document.querySelector('.settings-window [data-pin-typed] textarea')")
    b.js("(() => { const area = document.querySelector('.settings-window [data-pin-typed] textarea');"
         " area.value = '[{\"order\": 7}]'; area.dispatchEvent(new Event('input', {bubbles: true})); })()")
    press(b, ".settings-window [data-pin-typed-save]")
    pinned = until(b, "!!document.querySelector('.editor-canvas .step-mark-pinned[data-step=n]')", timeout=10)
    b.key("Escape", "Escape", 27)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    kept = until(b, "!!document.querySelector('.editor-canvas .step-mark-pinned[data-step=n]')", timeout=10)
    press(b, ".editor-canvas [data-unmark=n]")
    until(b, "!document.querySelector('.editor-canvas .step-mark-pinned')", timeout=5)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    time.sleep(1)  # the pins come after the steps
    gone = not b.js("!!document.querySelector('.editor-canvas .step-mark-pinned')")
    check(pinned and kept and gone, "data typed by hand pin a step, the pin stays after a reload, and unpinning ends it "
                                    "for good (plan 53)", json.dumps([pinned, kept, gone]))


def the_side_panel_folds(b):
    """Plan 51 (the owner, 5. 12.): the panel's button folds it to a strip of icons on a wide screen, nothing sticks
    out, the words stay for a screen reader (clipped, not removed) and show as a tooltip; the button expands it again."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/")
    loaded(b, "!!document.querySelector('.sidebar-toggle')")
    width = "Math.round(document.querySelector('.sidebar').getBoundingClientRect().width)"
    wide = b.js(width)
    fill(b, "#filter-q", "half typed")  # stays: the panel folds in place (review of plans 51-54, M12)
    b.js("window.walkStayed = true")
    press(b, ".sidebar-toggle")
    loaded(b, "document.body.classList.contains('sidebar-folded')")
    stayed = b.js("window.walkStayed === true && document.getElementById('filter-q').value === 'half typed'")
    folded = b.js(f"""(() => {{
      const link = document.querySelector('.sidebar .side-link[href="/insights"]');
      const words = link.querySelector('span:not(.swatch)');
      return {{width: {width}, overflow: document.documentElement.scrollWidth - innerWidth,
               words: words.textContent.trim().length > 0 && words.getBoundingClientRect().width <= 1,
               title: link.getAttribute('title') || '', shown: getComputedStyle(words).display !== 'none'}};
    }})()""")
    theme = b.js("document.documentElement.dataset.theme")
    look(b, "the side panel folded to a strip of icons", "sidebar-folded", theme, WIDE)
    # the owner, 7. 12.: the mouse over the folded panel unfolds it whole, over the page; away, it folds again
    b.mouse("mouseMoved", WIDE - 200, 400)
    time.sleep(0.4)
    beside = b.js(width)
    b.mouse("mouseMoved", 40, 300)
    peeked = until(b, f"{width} > 200 && document.querySelector('.sidebar .side-link[href=\"/insights\"] span')"
                      ".getBoundingClientRect().width > 20", timeout=5)
    page_left = b.js("Math.round(document.querySelector('main').getBoundingClientRect().left)")
    look(b, "the folded side panel under the mouse", "sidebar-peek", theme, WIDE)
    b.mouse("mouseMoved", WIDE - 200, 400)
    refolded = until(b, f"{width} < 100", timeout=5)
    check(beside < 100 and peeked and refolded and page_left == b.js("Math.round(document.querySelector('main')"
          ".getBoundingClientRect().left)"), "the folded panel unfolds under the mouse over the page and folds when "
          "it leaves (the owner, 7. 12.)", json.dumps([beside, peeked, refolded, page_left]))
    b.goto(base + "/")  # the choice was saved: a new page is folded too
    loaded(b, "document.body.classList.contains('sidebar-folded')")
    press(b, ".sidebar-toggle")
    loaded(b, "!document.body.classList.contains('sidebar-folded')")
    back = b.js(width)
    check(wide > 200 and folded["width"] < 100 and folded["overflow"] <= 0 and folded["words"] and folded["shown"]
          and folded["title"] and back == wide and stayed,
          "the panel's button folds it to a strip of icons, the words kept for a screen reader and as a tooltip, and "
          "expands it again (plan 51), in place (review M12)", json.dumps([wide, folded, back, stayed]))


def steps_are_copied_and_pasted(b):
    """TODO, 3. 12.: a step chosen on the canvas is copied (the clipboard's own event) and pasted with a name of its
    own, chosen, and one undo takes the paste."""
    flow = _in_the_database(_a_flow_on_days)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    b.click(".editor-canvas .vue-flow__node:nth-of-type(2)")
    loaded(b, "document.querySelectorAll('.editor-canvas .vue-flow__node.selected').length === 1")
    b.js("(() => { const data = new DataTransfer(); const step = document.querySelector('.editor-canvas .vue-flow__node.selected');"
         " step.dispatchEvent(new ClipboardEvent('copy', {clipboardData: data, bubbles: true}));"
         " window.walkCopied = data.getData('text/plain');"
         " const again = new DataTransfer(); again.setData('text/plain', window.walkCopied);"
         " step.dispatchEvent(new ClipboardEvent('paste', {clipboardData: again, bubbles: true})); })()")
    pasted = until(b, f"{STEPS} === 3", timeout=5)
    names = b.js("[...document.querySelectorAll('.editor-canvas .vue-flow__node.selected')].map(n => n.textContent)")
    b.key("z", "KeyZ", 90, modifiers=2)
    undone = until(b, f"{STEPS} === 2", timeout=5)
    check(pasted and len(names) == 1 and "Next 2" in names[0] and undone,
          "a step is copied and pasted with a name of its own, chosen, and one undo takes it (TODO, 3. 12.)",
          json.dumps([pasted, names, undone], ensure_ascii=False))
    errors.fresh(b)


def versions_in_the_editor(b):
    """Plan 30, Task 3: the saved versions listed; one opened read-only; an older one restored into the editor as
    an unsaved change that one Undo takes back."""
    flow = _in_the_database(_a_flow_on_days)  # version 1 made, version 2 in UAT
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    press(b, "[data-versions-open]")
    loaded(b, "document.querySelectorAll('[data-version]').length === 2")
    listed = b.js("[...document.querySelectorAll('[data-version]')].map(row => row.dataset.version)")
    _both_themes_and_a_phone(b, "versions-panel")
    press(b, "[data-version='1'] [data-version-restore]")
    restored = until(b, f"{STEPS} === 0", timeout=5)  # version 1: the empty workflow it was made as
    b.key("z", "KeyZ", 90, modifiers=2)
    undone = until(b, f"{STEPS} === 2", timeout=5)
    press(b, "[data-versions-open]")
    loaded(b, "!!document.querySelector('[data-version]')")
    press(b, "[data-changes]")
    one_panel = until(b, "!!document.querySelector('.changes') && !document.querySelector('[data-version]')", timeout=5)
    b.goto(base + f"/workflows/{flow}/editor?version=1")
    loaded(b, "!!document.querySelector('[data-viewing]')")
    read_only = b.js("!document.querySelector('[data-save-menu]') && !!document.querySelector('[data-viewing-back]')")
    check(listed == ["2", "1"] and restored and undone and one_panel and read_only,
          "the editor lists the versions, restores one as an unsaved change, gives way to Changes and opens one read-only "
          "(plan 30)", json.dumps([listed, restored, undone, one_panel, read_only]))
    errors.fresh(b)


def _a_flow_to_build_values_in(db, conditions=False):
    """Set fields and Rename fields behind the data; with `conditions` IF and Switch instead (plan 92)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Values by clicking")
    code = ("return [{json: {url: 'https://example.com/files/report.pdf', name: '  Ada Lovelace ', price: '12,50', tags: ['b', 'a'], who: {email: 'ada@example.com'}, rows: [{id: 1, n: 'x'}, {id: 2, n: 'y'}]}},"
            " {json: {url: 'https://example.com/second.txt', name: 'Bob', price: 3, tags: [], who: {email: 'bob@example.com'}}}];")

    def step(id, type, name, params, x):
        return {"id": id, "name": name, "type": type, "type_version": 1, "position": [x, 0], "params": params, "credentials": {}, "settings": {}}

    if conditions:
        two = [step("i", "if", "Dear", {"conditions": [{"left": "{{ json.price }}", "operator": "greater", "right": "10"}], "combine": "all"}, 480),
               step("w", "switch", "By name", {"value": "{{ json.name }}", "cases": [{"id": "1", "operator": "equals", "value": "Bob"}]}, 720)]
        into = (("m", "c"), ("c", "i"), ("c", "w"))
    else:
        rows = [{"name": "file", "value": "{{ json.url.split('/').pop() }}"}, {"name": "odd", "value": "{{ 'x' if json.url else 'y' }}"}]
        two = [step("s", "set", "Fields", {"fields": rows, "keep_others": True}, 480), step("r", "renameKeys", "Names", {"pairs": [{"name": "a", "value": "b"}]}, 720)]
        into = (("m", "c"), ("c", "s"), ("s", "r"))
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [step("m", "manualTrigger", "Start", {}, 0), step("c", "code", "Data", {"mode": "all", "code": code}, 240), *two],
        "edges": [{"from": one, "output": "main", "to": other, "input": "main"} for one, other in into]})
    return made.id


def _run_and_open(b, flow, step, steps=4):
    """The editor of the flow, which has run in it, with the window of the step."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === {steps}")
    press(b, "[data-run-button]")
    until(b, "/done|hotov/i.test(document.querySelector('.editor-status')?.textContent || '')", timeout=30)
    open_step(b, f".editor-canvas [data-step={step}]")
    loaded(b, "!!document.querySelector('.settings-window')")


def _typed_into_a_row(b, param, row, value):
    """An expression typed into the last field of a row in the step's window."""
    b.js(f"(() => {{ const i = [...[...document.querySelectorAll('[data-param={param}] .settings-row')].at({row}).querySelectorAll('.expr-field input')].at(-1);"
         f" i.value = {json.dumps(value)}; i.dispatchEvent(new Event('input', {{bubbles: true}})); i.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")


def _take_a_field(b, source, field):
    """The value of the window is made from the field of the source, picked from the list under it."""
    b.js(f"(() => {{ const s = document.querySelector('#build-from'); s.value = '{source}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    b.js("document.querySelector('#build-field').focus()")
    until(b, "[...document.querySelectorAll('#build-field-offered [role=option]')].filter((one) => one.offsetParent).length > 3")
    press(b, f"[data-offered-value='{field}']")


def _the_window_holds_still(b, window, rows, result):
    """What the review of plan 91 found with the mouse and the keys: of the fields two were in sight; Enter used half of a name; Use
    went away under the pointer as the result came; the arrows on the source took the field away; a long value pushed Use out."""
    before = b.js(f"{rows}.length")
    b.click("[data-build-new]")
    loaded(b, window)
    place = b.centre("[data-build-use]")
    b.js("document.querySelector('#build-field').focus()")
    until(b, "document.activeElement.getAttribute('aria-expanded') === 'true'")
    seen = b.js("(() => { const { top, bottom } = document.querySelector('.build-body').getBoundingClientRect(); const list = document.querySelector('#build-field-offered').getBoundingClientRect();"
                " return [...document.querySelectorAll('#build-field-offered [role=option]')].map((one) => one.getBoundingClientRect()).filter((one) => one.top >= top && one.bottom <= Math.min(bottom, list.bottom) + 1).length; })()")
    b.type_text("ur")
    b.enter()
    stays = b.js(window)
    b.type_text("l")
    b.mouse("mouseMoved", *place)
    b.mouse("mousePressed", *place, 1)
    until(b, f"{result} === 'https://example.com/files/report.pdf'")
    b.mouse("mouseReleased", *place)
    used = until(b, f"!({window}) && {rows}.length === {before + 1}") and b.js(f"{rows}.at(-1)")
    check(seen >= 6 and stays and used == ["url", "{{ json.url }}"], "in the window of a value the fields are in sight, Enter in one sends nothing, and one press of Use uses it (review of plan 91)",
          json.dumps([seen, stays, used], ensure_ascii=False))
    if b.js(window):
        b.key("Escape", "Escape", 27)
        until(b, f"!({window})")

    b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
    loaded(b, window)
    b.js("document.querySelector('#build-from').focus()")
    b.key("ArrowDown", "ArrowDown", 40)
    down = until(b, "document.querySelector('#build-from').value === 'item'") and b.js("document.activeElement.id")
    b.key("ArrowUp", "ArrowUp", 38)
    back = until(b, "document.querySelector('#build-from').value === 'input'") and b.js("[document.activeElement.id, document.querySelector('#build-field')?.value]")
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    kept = []
    for value in ("{{ json.url.length }}", '{{ json.url | replace("a", "' + "x" * 6000 + '") }}'):  # and a long one leaves Use in sight
        _typed_into_a_row(b, "fields", -1, value)
        b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
        loaded(b, window)
        until(b, f"!!{result}")
        in_sight = b.js("document.querySelector('[data-build-use]').getBoundingClientRect().bottom < Math.min(innerHeight, document.querySelector('.build-window').getBoundingClientRect().bottom)")
        b.click("[data-build-use]")
        kept.append([in_sight, until(b, f"!({window})"), b.js(f"{rows}.at(-1)[1] === {json.dumps(value)}")])
        if b.js(window):
            b.key("Escape", "Escape", 27)
            until(b, f"!({window})")
    check(down == "build-from" and back == ["build-from", "url"] and kept == [[True, True, True]] * 2,
          "the arrows go through what a value is made from and lose no field; one opened and used without a change is what it was, a long one too", json.dumps([down, back, kept], ensure_ascii=False))


def a_value_is_built_by_clicking(b):
    """Plan 91 (the owner, 28. 12.: a window where it is clicked together and the result is seen)."""
    flow = _in_the_database(_a_flow_to_build_values_in)
    result, text = "(document.querySelector('[data-build-result] .sr-only') || {}).textContent", "(document.querySelector('[data-build-text]') || {}).textContent"
    window = "!!document.querySelector('[data-build-window][open]')"
    rows = "[...document.querySelectorAll('.settings-window [data-param=fields] .settings-row')].map((row) => [...row.querySelectorAll('input')].map((one) => one.value))"
    under = "[...document.querySelectorAll('[data-row-preview]')].map((one) => one.textContent.trim())"
    _run_and_open(b, flow, "s")
    shown = until(b, f"{under}.length === 2")
    check(shown and b.js(under) == ["Výsledek: report.pdf", "Výsledek: x"], "each row of Set fields shows what its value gives (plan 91)", json.dumps(b.js(under), ensure_ascii=False))

    # a new value by the keyboard alone
    b.js("document.querySelector('[data-build-new]').focus()")
    b.enter()
    loaded(b, window)
    began = until(b, "document.activeElement.id === 'build-name'")
    b.type_text("jmeno")
    for _ in range(3):  # past the next item and the source
        b.tab()
    b.type_text("lovel")  # found by the value it has too
    b.key("ArrowDown", "ArrowDown", 40)
    b.enter()
    # of a text with blanks around it only the words are wanted: their change comes with it (plan 95)
    picked = until(b, f"{result} === 'Ada Lovelace'") and b.js("!!document.querySelector('[data-change=trim]')")
    b.js("document.querySelector('[data-add-change]').focus()")
    b.enter()
    until(b, "document.activeElement.matches('[data-change-menu] input')")
    b.type_text("velka")
    b.enter()
    until(b, "!!document.querySelector('[data-change=case]') && !document.querySelector('[data-change-menu]')")
    until(b, f"{result} === 'ADA LOVELACE'")
    stages = b.js("[...document.querySelectorAll('[data-build-stage] .build-shown')].map((one) => one.textContent)")
    said = b.js(f"[{result}, {text}, document.activeElement.tagName]")
    _both_themes_and_a_phone(b, "build-window")
    b.js("document.querySelector('#build-name').focus()")
    b.enter()  # in the name it uses the value, as in any form; elsewhere it picks from a list
    made = until(b, f"!({window}) && {rows}.length === 3") and b.js(f"[{rows}[2], document.activeElement.matches('[data-build-new]')]")
    until(b, f"{under}.length === 3")
    check(began and picked and stages == ["··Ada Lovelace·", "Ada Lovelace"] and said == ["ADA LOVELACE", "{{ json.name | text | trim | upper }}", "SELECT"]
          and made == [["jmeno", "{{ json.name | text | trim | upper }}"], True] and b.js(under)[2] == "Výsledek: ADA LOVELACE",
          "a value is built in its window by the keyboard alone: the name, what from, two changes (the blanks around it went by themselves), each with its result, and the row has it (plan 91)",
          json.dumps([began, picked, stages, said, made, b.js(under)], ensure_ascii=False))

    # another field in its place: the change of the blanks goes with the first one, and the focus is where a click or Tab took it (review of plan 95)
    taken = []
    for away in (lambda: b.click("#build-name"), b.tab):
        b.click("[data-build-new]")
        loaded(b, window)
        b.click("#build-field")
        b.type_text("lovel")
        b.key("ArrowDown", "ArrowDown", 40)
        b.enter()
        with_blanks = until(b, "!!document.querySelector('[data-change=trim]')")
        b.js("document.querySelector('#build-field').select()")
        b.type_text("url")
        b.key("Escape", "Escape", 27)  # the list alone
        away()
        gone = until(b, "!document.querySelector('[data-change=trim]')")
        time.sleep(0.2)
        taken.append([with_blanks, gone, b.js("document.activeElement.id || Object.keys(document.activeElement.dataset).join()")])
        b.key("Escape", "Escape", 27)
        until(b, f"!({window})")
    check(taken == [[True, True, "build-name"], [True, True, "addChange"]], "another field chosen takes the change of the first one's blanks away, and the focus is where a click or Tab took it",
          json.dumps(taken))

    # one written by hand is read back; another item; Escape leaves it as it was
    b.click("[data-build-row]")
    loaded(b, window)
    until(b, f"{result} === 'report.pdf'")
    read = b.js("[document.querySelector('#build-field').value, document.querySelector('[data-setting=by] input').value, document.querySelector('[data-setting=take] select').value]")
    press(b, "[data-build-item] button:last-child")
    second = until(b, f"{result} === 'second.txt'")
    b.js("(() => { const s = document.querySelector('[data-setting=take] select'); s.value = 'nth'; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    third = until(b, f"{result} === ''") or until(b, "!!document.querySelector('[data-build-result] .build-nothing, [data-build-result] .sr-only')")
    press(b, "[data-chip='.']")
    until(b, f"{result} === 'com/second'")
    dotted = b.js(f"[{result}, {text}]")
    b.key("Escape", "Escape", 27)
    kept = until(b, f"!({window})") and b.js(f"[!!document.querySelector('.settings-window'), {rows}[0][1], document.activeElement.matches('[data-build-row]')]")
    # at the last item its button takes no focus: it went out of the window, and Escape closed the step's window as well
    b.click("[data-build-row]")
    until(b, f"{result} === 'report.pdf'")
    b.js("document.querySelector('[data-build-item] button:last-child').focus()")
    b.enter()
    until(b, f"{result} === 'second.txt'")
    within = b.js("document.activeElement.matches('[data-build-item] button:first-child')")
    b.key("Escape", "Escape", 27)
    alone = until(b, f"!({window})") and b.js("!!document.querySelector('.settings-window')")
    check(within and alone, "at the last item the focus stays in the window, and Escape closes that one alone", json.dumps([within, alone]))
    check(read == ["url", "/", "last"] and second and third and dotted == ["com/second", '{{ json.url | split(".") | at(1) }}'] and kept == [True, "{{ json.url.split('/').pop() }}", True],
          "a value written by hand is read into the window, looked at for another item, and Escape leaves it as it was", json.dumps([read, second, third, dotted, kept], ensure_ascii=False))

    # one that is more than the window can show
    b.js("document.querySelectorAll('[data-build-row]')[1].click()")
    unread = until(b, "!!document.querySelector('[data-build-unread]')")
    b.key("Escape", "Escape", 27)
    untouched = until(b, f"!({window})") and b.js(f"{rows}[1][1]")
    b.js("document.querySelectorAll('[data-build-row]')[1].click()")
    loaded(b, "!!document.querySelector('[data-start-anew]')")
    press(b, "[data-start-anew]")
    loaded(b, "!!document.querySelector('#build-from')")
    # an earlier step, a mistake at the change that makes it, and one after it
    _take_a_field(b, "step:Data", "name")
    until(b, f"{result} === 'Ada Lovelace'")
    of_step = b.js(text)
    for change in ("rounded", "pad"):
        press(b, "[data-add-change]")
        press(b, f"[data-pick={change}]")
    failed = until(b, "!!document.querySelector('[data-build-stage=\"2\"] .build-error')") and b.js(
        "[document.querySelector('[data-build-stage=\"2\"] .build-error').textContent, document.querySelector('[data-build-result] .build-error').textContent]")
    shoot(b, "build-window-mistake")
    b.phone(390, 844)
    wide = b.js("[document.querySelector('.build-window').scrollWidth > 390, ...[...document.querySelectorAll('.build-window *')].filter((one) => one.getBoundingClientRect().right > 391"
                " && one.offsetParent).map((one) => one.className || one.tagName).slice(0, 5)]")
    shoot(b, "build-window-on-a-phone")
    b.desktop(WIDE, HEIGHT)
    press(b, "[data-change=rounded] [data-change-remove]")  # the mistake goes with it, the window stays (it vanished)
    mended = until(b, f"({window}) && {result} === 'Ada Lovelace'")
    press(b, "[data-change=pad] [data-change-remove]")
    _take_a_field(b, "input", "rows")
    until(b, "(document.querySelector('[data-build-result] .build-kind') || {}).textContent === 'seznam'")
    press(b, "[data-add-change]")
    press(b, "[data-pick=pluck]")
    until(b, "document.querySelectorAll('[data-setting=field] [role=option]').length === 2")
    names = b.js("[...document.querySelectorAll('[data-setting=field] [role=option]')].map((one) => one.textContent.trim())")
    press(b, "[data-setting=field] [data-offered-value='n']")
    plucked = until(b, f"{result} === '[\"x\", \"y\"]'")
    check(mended and names == ["id", "n"] and plucked, "a change with a mistake is removed and the value goes on; the fields of a list's elements are offered",
          json.dumps([mended, names, plucked, b.js(result)], ensure_ascii=False))
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    check(unread and untouched == "{{ 'x' if json.url else 'y' }}" and of_step == '{{ origin["Data"].name | text | trim }}'
          and failed == ["„Ada Lovelace“ není číslo.", "Zastaví se to u „Zaokrouhlit“."] and wide == [False],
          "what the window cannot read it says and leaves alone; an earlier step is read by its name; a mistake stands at its change; it fits a phone",
          json.dumps([unread, untouched, of_step, failed, wide], ensure_ascii=False))

    # all of it is one step back; no window where the values are names
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    b.key("z", "KeyZ", 90, modifiers=2)
    open_step(b, ".editor-canvas [data-step=s]")
    undone = until(b, f"{rows}.length === 2")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=r]")
    loaded(b, "!!document.querySelector('.settings-window [data-add-row]')")
    check(undone and b.js("!document.querySelector('[data-build-new], [data-build-row]')"), "one Undo takes a built value back; Rename fields, whose values are names, has no window for them")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=s]")
    loaded(b, "!!document.querySelector('.settings-window [data-build-new]')")
    _the_window_holds_still(b, window, rows, result)
    errors.fresh(b)


def a_value_is_joined_from_several(b):
    """Plan 92 (the owner, 28. 12.): fields put together into one value, each with its own changes."""
    flow = _in_the_database(_a_flow_to_build_values_in)
    result, text = "(document.querySelector('[data-build-result] .sr-only') || {}).textContent", "(document.querySelector('[data-build-text]') || {}).textContent"
    window = "!!document.querySelector('[data-build-window][open]')"
    strip = "[...document.querySelectorAll('[data-build-parts] > :is(textarea, [data-part])')].map((one) => one.value || one.textContent)"
    last_row = "[...[...document.querySelectorAll('.settings-window [data-param=fields] .settings-row')].at(-1).querySelectorAll('input')].map((one) => one.value)"
    _run_and_open(b, flow, "s")
    loaded(b, "!!document.querySelector('[data-build-new]')")  # on a slow machine the rows come a while behind the window

    # by the keyboard alone, with a change on the first one
    b.js("document.querySelector('[data-build-new]').focus()")
    b.enter()
    loaded(b, window)
    until(b, "document.activeElement.id === 'build-name'")
    b.type_text("kontakt")
    for _ in range(3):  # past the next item and the source
        b.tab()
    b.type_text("name")
    b.key("ArrowDown", "ArrowDown", 40)
    b.enter()
    until(b, f"{result} === 'Ada Lovelace'")  # with the change that takes the blanks around it away: past it and Add
    for _ in range(3):
        b.tab()
    joins = b.js("document.activeElement.matches('[data-join]')")
    b.enter()
    offered = until(b, "document.activeElement.id === 'build-field' && document.activeElement.value === '' && document.activeElement.getAttribute('aria-expanded') === 'true'")
    b.type_text("email")
    b.key("ArrowDown", "ArrowDown", 40)
    b.enter()
    both = until(b, f"{result} === 'Ada Lovelace ada@example.com'")
    b.js("document.querySelector('[data-part=\"0\"]').focus()")
    b.enter()
    until(b, "document.querySelector('#build-field').value === 'name'")
    _typed(b, "[data-part-text='1']", " <")
    _typed(b, "[data-part-text='2']", ">")
    said = until(b, f"{result} === 'Ada Lovelace <ada@example.com>'") and b.js(f"[{text}, {strip}]")
    _both_themes_and_a_phone(b, "build-window-joined")
    b.js("document.querySelector('#build-name').focus()")
    b.enter()
    made = until(b, f"!({window})") and b.js(last_row)
    check(joins and offered and both and said == ["{{ json.name | text | trim }} <{{ json.who.email }}>", ["", "Ada Lovelace", " <", "ada@example.com", ">"]] and made == ["kontakt", "{{ json.name | text | trim }} <{{ json.who.email }}>"],
          "two fields are joined into one value by the keyboard, one of them changed, with texts between and around (plan 92)", json.dumps([joins, offered, both, said, made], ensure_ascii=False))

    # read back; a mistake in the value that is not open; one taken away, with the brackets around it
    b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
    loaded(b, window)
    until(b, f"{result} === 'Ada Lovelace <ada@example.com>'")
    read = b.js(strip)
    press(b, "[data-part='1']")
    press(b, "[data-add-change]")
    press(b, "[data-pick=rounded]")
    until(b, "!!document.querySelector('[data-part=\"1\"].is-wrong')")
    press(b, "[data-part='0']")
    failed = b.js("[(document.querySelector('[data-build-result] .build-error') || {}).textContent, !!document.querySelector('[data-part=\"1\"].is-wrong')]")
    shoot(b, "build-window-joined-mistake")
    press(b, "[data-part='1']")
    press(b, "[data-part-remove]")
    alone = until(b, f"{result} === 'Ada Lovelace'") and b.js(f"[!document.querySelector('[data-build-parts]'), {text}]")
    b.key("Escape", "Escape", 27)
    kept = until(b, f"!({window})") and b.js(f"{last_row}[1]")
    check(read == ["", "Ada Lovelace", " <", "ada@example.com", ">"] and failed == ["Zastaví se to u hodnoty 2.", True] and alone == [True, "{{ json.name | text | trim }}"] and kept == "{{ json.name | text | trim }} <{{ json.who.email }}>",
          "a joined value is read back, a mistake stands at its value, one taken away leaves nothing of the brackets around it, and Escape leaves it all", json.dumps([read, failed, alone, kept], ensure_ascii=False))

    # as the import from n8n writes it: read, and left to the letter when nothing is changed
    theirs = "{{ json.name|text ~ ', ' ~ json.who.email|text }}"
    _typed_into_a_row(b, "fields", -1, theirs)
    b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
    loaded(b, window)
    until(b, f"{result} === '  Ada Lovelace , ada@example.com'")
    imported = b.js(strip)
    press(b, "[data-build-use]")
    check(imported == ["", "  Ada Lovelace ", ", ", "ada@example.com", ""] and until(b, f"!({window})") and b.js(f"{last_row}[1]") == theirs, "fields joined by the import from n8n are read too, and stay to the letter when nothing is changed",
          json.dumps([imported, b.js(last_row)], ensure_ascii=False))

    # what the row will have is asked about, not what the window would write for the same: a number + a text fails in a run
    below = "[...document.querySelectorAll('[data-row-preview]')].at(-1).textContent.trim()"
    _typed_into_a_row(b, "fields", -1, '{{ json.rows.length + " Kč" }}')
    until(b, f"{below}.includes('~')")
    b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
    loaded(b, window)
    agrees = until(b, f"((document.querySelector('[data-build-result] .build-error') || {{}}).textContent || '').trim() === {below}")
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    # a value of many lines is one in the strip; of one that is emptied nothing is known, and the result says which it is; Enter begins a line
    _typed_into_a_row(b, "fields", -1, '{{ json.url | replace("/", "\\n") }}: {{ json.name | trim }}')
    b.js("[...document.querySelectorAll('[data-build-row]')].at(-1).click()")
    loaded(b, window)
    until(b, f"{result}?.endsWith(': Ada Lovelace')")
    first = "document.querySelector('[data-part=\"0\"]')"
    lines = b.js(f"[{first}.textContent, {first}.offsetHeight < 45]")
    _typed(b, "#build-field", "")
    _typed(b, "#build-field", "", "change")
    emptied = until(b, f"{first}.textContent === '…'") and b.js("document.querySelector('[data-build-result] .hint').textContent")
    b.js("document.querySelector('[data-part-text=\"1\"]').focus()")
    b.key("End", "End", 35)
    b.enter()
    begun = until(b, "document.querySelector('[data-part-text=\"1\"]').value === ': \\n'")
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    check(agrees and lines == ["https:↵↵example.com↵files↵report.pdf", True] and emptied == "Doplň hodnotu 1 a výsledek bude tady." and begun,
          "the window says what the row will give; a value of many lines is one in the strip, an unfinished one is named, and a text may have more lines (review of plan 92)",
          json.dumps([agrees, lines, emptied, begun, b.js(below)], ensure_ascii=False))
    errors.fresh(b)


def a_condition_is_built_by_clicking(b):
    """Plan 92 (the owner, 28. 12.): what is compared, how and with what, in a window that says whether it is met."""
    flow = _in_the_database(lambda db: _a_flow_to_build_values_in(db, conditions=True))
    window, result = "!!document.querySelector('[data-build-window][open]')", "(document.querySelector('[data-build-result] .sr-only') || {}).textContent"
    said = "((one) => [...one.querySelectorAll('.condition-holds, .condition-says')].map((some) => some.textContent.trim()).join(' '))"  # without how many items
    says = f"{said}(document.querySelector('[data-build-result]') || document.body)"
    rows = "[...document.querySelectorAll('.settings-window [data-param=conditions] .settings-row')].map((row) => [...row.querySelectorAll('input, select')].map((one) => one.value))"
    under = f"[...document.querySelectorAll('[data-row-preview]')].map({said})"
    _run_and_open(b, flow, "i")
    shown = until(b, f"{under}.length === 1") and b.js(under)

    # by the keyboard alone
    b.js("document.querySelector('[data-build-new]').focus()")
    b.enter()
    loaded(b, window)
    began = until(b, "document.activeElement.id === 'build-field'") and b.js("[!document.querySelector('#build-name'), document.querySelector('#build-title').textContent]")
    b.type_text("email")
    b.key("ArrowDown", "ArrowDown", 40)
    b.enter()
    until(b, f"{says}.startsWith('Neplatí')")
    for _ in range(3):
        b.tab()
    on_operator = b.js("document.activeElement.id")
    b.key("ArrowDown", "ArrowDown", 40)
    b.key("ArrowDown", "ArrowDown", 40)
    b.tab()
    b.tab()
    b.type_text("example.com")
    met = until(b, f"{says} === 'Platí „ada@example.com“ obsahuje „example.com“'")
    _both_themes_and_a_phone(b, "build-condition")
    b.tab()
    b.tab()
    b.enter()
    made = until(b, f"!({window}) && {rows}.length === 2") and b.js(f"[{rows}[1], document.activeElement.matches('[data-build-new]')]")
    until(b, f"{under}.length === 2")
    check(shown == ["Platí „12,50“ je větší než „10“"] and began == [True, "Naklikat podmínku"] and on_operator == "build-operator" and met and made == [["{{ json.who.email }}", "contains", "example.com"], True]
          and b.js(under)[1] == "Platí „ada@example.com“ obsahuje „example.com“", "a condition is built in its window by the keyboard alone, and every row says whether it is met and why (plan 92)",
          json.dumps([shown, began, on_operator, met, made, b.js(under)], ensure_ascii=False))

    # read back, for the other item; is empty needs nothing beside it; Escape leaves it as it was
    b.click("[data-build-row]")
    loaded(b, window)
    until(b, f"{says}.startsWith('Platí')")
    press(b, "[data-build-item] button:last-child")
    other = until(b, f"{says} === 'Neplatí „3“ je větší než „10“'")
    choose(b, "build-operator", "is_empty")
    empty = until(b, f"{says} === 'Neplatí „3“ je prázdné'") and b.js("!document.querySelector('#build-right')")
    choose(b, "build-operator", "less")
    _typed(b, "#build-right", "abc")
    refused = until(b, "(document.querySelector('[data-build-result] .condition-problem') || {}).textContent === '„3“ a „abc“ nejde porovnat pomocí „je menší než“.'")
    b.key("Escape", "Escape", 27)
    kept = until(b, f"!({window})") and b.js(f"[!!document.querySelector('.settings-window'), {rows}[0]]")
    check(other and empty and refused and kept == [True, ["{{ json.price }}", "greater", "10"]], "a condition is read back, looked at for another item, said when it cannot be compared, and Escape leaves it as it was",
          json.dumps([other, empty, refused, kept, b.js(says)], ensure_ascii=False))

    # while an answer is on its way: the old one is greyed and says what it was worked out for, and nothing in the window moves as the first
    # one comes (found while the plan was simplified: "is less than" stood beside the verdict of "is greater than"; the line went 58 px down)
    b.js("(() => { window.atOnce = window.fetch; window.fetch = async (...asked) => { if (String(asked[0]).includes('expression-preview')) await new Promise((done) => setTimeout(done, 900)); return window.atOnce(...asked); }; })()")
    pick = "(() => { const s = document.querySelector('[data-param=conditions] .settings-row select'); s.value = '%s'; s.dispatchEvent(new Event('change', {bubbles: true})); })()"
    b.js(pick % "less")
    time.sleep(0.4)
    old = b.js(f"[{under}[0], !!document.querySelector('[data-row-preview].is-waiting')]")
    newer = until(b, f"{under}[0] === 'Neplatí „12,50“ je menší než „10“'") and b.js("!document.querySelector('[data-row-preview].is-waiting')")
    b.js(pick % "greater")
    b.click("[data-build-row]")
    loaded(b, window)
    places = "[...document.querySelectorAll('#build-from, [data-comparison], [data-build-use]')].map((one) => Math.round(one.getBoundingClientRect().top))"
    time.sleep(0.3)  # the window has opened, the answer is still on its way
    before = b.js(f"[{places}, (document.querySelector('[data-build-item]') || {{}}).textContent]")
    until(b, f"{says}.startsWith('Platí')")
    after = b.js(f"[{places}, document.querySelector('[data-build-item]').textContent]")
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    b.js("window.fetch = window.atOnce")
    check(old == ["Platí „12,50“ je větší než „10“", True] and newer and before[1] == after[1] == "‹Položka 1 z 2›" and before[0] == after[0], "while an answer is on its way the old one is greyed and still true, and the line of the window does not move as it comes",
          json.dumps([old, newer, before, after], ensure_ascii=False))

    # an expression typed beside it stays one, to the letter
    _typed_into_a_row(b, "conditions", 0, "{{ json.tags | length }}")
    b.click("[data-build-row]")
    loaded(b, window)
    typed = until(b, f"{says} === 'Platí „12,50“ je větší než „2“'") and b.js("[document.querySelector('[data-right-kind]').value, document.querySelector('#build-right').value]")
    press(b, "[data-build-use]")
    until(b, f"!({window})")
    check(typed == ["expression", "{{ json.tags | length }}"] and b.js(f"{rows}[0]") == ["{{ json.price }}", "greater", "{{ json.tags | length }}"], "an expression typed beside a condition is shown and stays as it is",
          json.dumps([typed, b.js(rows)], ensure_ascii=False))

    # Switch's value: the same window, without a name and a comparison
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=w]")
    loaded(b, "!!document.querySelector('[data-build-value]')")
    b.click("[data-build-value]")
    loaded(b, window)
    until(b, f"{result} === '  Ada Lovelace '")  # the line moves down as the first answer comes
    alone = b.js("[!document.querySelector('#build-name'), !document.querySelector('[data-comparison]')]")
    press(b, "[data-add-change]")
    press(b, "[data-pick=trim]")
    until(b, f"{result} === 'Ada Lovelace'")
    press(b, "[data-build-use]")
    value = until(b, f"!({window})") and b.js("[document.querySelector('#param-value').value, document.activeElement.matches('[data-build-value]')]")
    check(alone == [True, True] and value == ["{{ json.name | text | trim }}", True], "the value of Switch is built in the window too", json.dumps([alone, value], ensure_ascii=False))
    errors.fresh(b)


def _orders_to_sort(db):
    """Ten orders, and IF, Filter and Switch behind them (plans 93 and 94); one order has no price: nobody can compare it. And a single
    answer that ends with the end of a line, as what a command prints, with a Switch of its own."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Orders to sort")
    code = ("return [[250, 'paid', ''], [40, 'paid', 'vip'], [80, 'new', ''], [900, 'new', ''], [120, 'paid', ''], [15, 'gone', 'vip'], [60, 'paid', ''], [70, 'new', ''], [300, 'paid', 'vip'], [10, 'new', '']]"
            ".map(([price, state, kind]) => ({json: {price, state, kind}}));")
    dear = [{"left": "{{ json.price }}", "operator": "greater", "right": "100"}]
    cases = [{"id": "1", "operator": "equals", "value": "paid"}, {"id": "2", "operator": "equals", "value": "new"}]
    line = "return {said: 'newest\\n'};"

    def step(id, type, name, params, x, y=0):
        return {"id": id, "name": name, "type": type, "type_version": 3 if type == "switch" else 1, "position": [x, y], "params": params, "credentials": {}, "settings": {}}

    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [step("m", "manualTrigger", "Start", {}, 0), step("c", "code", "Data", {"mode": "all", "code": code}, 240),
                                                       step("i", "if", "Important", {"conditions": dear, "combine": "all"}, 480), step("w", "switch", "By state", {"value": "{{ json.state }}", "cases": cases, "other": False}, 480, 200),
                                                       step("f", "filter", "Gap", {"conditions": [*dear, {"left": "{{ json.kind }}", "operator": "equals", "right": "vip", "group": 5}], "combine": "all"}, 480, 400),
                                                       step("l", "code", "Line", {"mode": "each", "code": line}, 240, 600), step("z", "switch", "By line", {"value": "{{ json.said }}", "cases": cases, "other": False}, 480, 600)],
        "edges": [{"from": one, "output": "main", "to": other, "input": "main"} for one, other in (("m", "c"), ("c", "i"), ("c", "w"), ("c", "f"), ("m", "l"), ("l", "z"))]})
    return made.id


def conditions_in_groups_and_how_many_items(b):
    """Plans 93 and 94 (the owner, 28. 12.): (the price over 100 and paid) or VIP, and for how many of the items that holds."""
    flow = _in_the_database(_orders_to_sort)
    window = "!!document.querySelector('[data-build-window][open]')"
    words = "((one) => (one ? one.textContent.replace(/\\s+/g, ' ').trim() : ''))"
    under = f"[...document.querySelectorAll('.settings-window [data-row-preview]')].map({words})"
    together = f"{words}(document.querySelector('[data-together]'))"
    rows = "[...document.querySelectorAll('.settings-window [data-param=conditions] .settings-row')].map((row) => [...row.querySelectorAll('input, select')].map((one) => one.value).join(' ') + ' @' + row.closest('[data-group]').dataset.group)"
    # before any run the window says that there are no data (it waited for good); groups an API client numbered 1 and 5 are the first and the second
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")
    open_step(b, ".editor-canvas [data-step=f]")
    loaded(b, "document.querySelectorAll('[data-build-row]').length === 2")
    b.js("document.querySelectorAll('[data-build-row]')[1].click()")
    loaded(b, window)
    empty = until(b, "!!document.querySelector('[data-build-no-data]')")
    second = b.js("[document.querySelector('#build-group').selectedOptions[0]?.textContent, document.querySelectorAll('#build-group option').length]")
    b.key("Escape", "Escape", 27)
    until(b, f"!({window})")
    b.js("document.querySelectorAll('[data-build-row]')[0].click()")
    loaded(b, window)
    choose(b, "build-group", "2")
    press(b, "[data-build-use]")
    joined = until(b, f"!({window})") and b.js(rows)
    check(empty and second == ["Skupina 2", 3] and joined == ["{{ json.kind }} equals vip @1", "{{ json.price }} greater 100 @1"], "the window of a condition says that there are no data yet; groups numbered with a gap are the first and the second",
          json.dumps([empty, second, joined], ensure_ascii=False))
    _run_and_open(b, flow, "i", steps=7)
    one = until(b, f"{under}[0] === 'Platí „250“ je větší než „100“ Platí pro 4 z 10 položek'") and b.js("!document.querySelector('[data-together]')")

    def build(selector, field, right):
        b.js(f"document.querySelector({json.dumps(selector)}).focus()")
        b.enter()
        loaded(b, window)
        until(b, "document.activeElement.id === 'build-field'")
        b.type_text(field)
        b.key("ArrowDown", "ArrowDown", 40)
        b.enter()
        _typed(b, "#build-right", right)

    build("[data-build-new]", "state", "paid")
    met = until(b, f"{words}(document.querySelector('[data-build-result] [data-counted]')) === 'Platí pro 5 z 10 položek'")
    choices = b.js("[...document.querySelectorAll('#build-group option')].map((one) => one.textContent)")
    press(b, "[data-build-use]")
    two = until(b, f"{together} === 'Dohromady Platí Platí pro 3 z 10 položek'") and b.js(f"[...document.querySelectorAll('.settings-joins')].map({words})")
    build("[data-add-group]", "kind", "vip")
    chosen = b.js("document.querySelector('#build-group').selectedOptions[0].textContent")
    press(b, "[data-build-use]")
    focus = "((one) => [one.getAttribute('aria-label'), one.closest('[data-group]')?.dataset.group])(document.activeElement)"
    landed = [b.js(focus)]  # the button that opened the window is gone with the first group
    grouped = until(b, f"{together} === 'Dohromady Platí Platí pro 5 z 10 položek'") and b.js(
        f"[{rows}, [...document.querySelectorAll('.settings-joins')].map({words}), [...document.querySelectorAll('.settings-group-head')].map({words}), !!document.querySelector('[data-groups-said]')]")
    _both_themes_and_a_phone(b, "conditions-in-groups")
    check(one and met and choices == ["Skupina 1", "Nová skupina"] and two == ["a zároveň"] and chosen == "Nová skupina"
          and grouped == [["{{ json.price }} greater 100 @1", "{{ json.state }} equals paid @1", "{{ json.kind }} equals vip @2"], ["a zároveň", "nebo"], ["Skupina 1 Platí", "Skupina 2 Neplatí"], True],
          "(a and b) or c is built by clicking, and every condition, group and all of them together say whether they are met and by how many items (plans 93 and 94)",
          json.dumps([one, met, choices, two, chosen, grouped, b.js(together)], ensure_ascii=False))

    # the run does what was said; the other way round; a condition moves to another group, and with its last one a group is gone
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    press(b, "[data-run-button]")
    ran = until(b, "/done|hotov/i.test(document.querySelector('.editor-status')?.textContent || '')", timeout=30)
    open_step(b, ".editor-canvas [data-step=i]")
    until(b, f"{together} === 'Dohromady Platí Platí pro 5 z 10 položek'")
    counts = f"[...document.querySelectorAll('.settings-window .items-count')].map({words})"
    until(b, f"{counts}.length === 3")  # of the input, and of both outputs
    gave = b.js(counts)
    b.js("(() => { window.atOnce = window.fetch; window.fetch = async (...asked) => { if (String(asked[0]).includes('expression-preview')) await new Promise((done) => setTimeout(done, 900)); return window.atOnce(...asked); }; })()")
    choose(b, "param-combine", "any")
    time.sleep(0.4)
    greyed = b.js("[...document.querySelectorAll('[data-together], .settings-group-head .condition-holds')].map((one) => getComputedStyle(one).opacity < 0.6)")
    other = until(b, f"{together} === 'Dohromady Neplatí Platí pro 2 z 10 položek'") and b.js(f"[...document.querySelectorAll('.settings-joins')].map({words})")
    greyed.append(b.js("getComputedStyle(document.querySelector('[data-together]')).opacity === '1'"))
    b.js("window.fetch = window.atOnce")
    choose(b, "param-combine", "all")
    b.js("document.querySelectorAll('[data-build-row]')[1].click()")
    loaded(b, window)
    choose(b, "build-group", "2")
    press(b, "[data-build-use]")
    moved = until(b, f"{rows}.length === 3 && {rows}[2].includes('state')") and b.js(rows)
    landed.append(b.js(focus))
    check(landed == [["Naklikat podmínku 3", "2"]] * 2, "the focus goes to the condition that began a new group, and with one that moved to another", json.dumps(landed, ensure_ascii=False))
    b.js("document.querySelectorAll('[data-remove-row]')[0].click()")
    gone = until(b, f"{rows}.length === 2 && !document.querySelector('.settings-group')") and b.js(rows)
    check(greyed == [True] * 4, "while a newer answer is on its way what is said of the groups and of all of them is greyed", json.dumps(greyed))
    check(ran and gave[1:] == ["Položky: 5", "Položky: 5"] and other == ["nebo", "a zároveň"] and moved == ["{{ json.price }} greater 100 @1", "{{ json.kind }} equals vip @2", "{{ json.state }} equals paid @2"]
          and gone == ["{{ json.kind }} equals vip @1", "{{ json.state }} equals paid @1"], "a run lets through as many as was said; Combine turns both words round; a condition moves to another group, and one without a condition is gone",
          json.dumps([ran, gave, other, moved, gone], ensure_ascii=False))

    # as many changes in a row as one likes: one question at a time, and the last one is answered (each asked by itself, and the last were refused)
    b.js("(() => { window.atOnce = window.fetch; [window.flying, window.mostFlying, window.sent] = [0, 0, 0]; window.fetch = async (...asked) => { if (!String(asked[0]).includes('expression-preview')) return window.atOnce(...asked);"
         " window.sent += 1; window.flying += 1; window.mostFlying = Math.max(window.flying, window.mostFlying); await new Promise((done) => setTimeout(done, 700));"
         " try { return await window.atOnce(...asked); } finally { window.flying -= 1; } }; })()")
    for _ in range(9):
        b.js("(() => { const one = document.querySelector('.settings-window .settings-condition select'); one.selectedIndex = (one.selectedIndex + 1) % 8; one.dispatchEvent(new Event('change', {bubbles: true})); })()")
        time.sleep(0.35)
    last = until(b, "document.querySelector('.settings-condition select').value === 'not_equals'") and until(b, f"{under}[0] === 'Platí „“ nerovná se „vip“ Platí pro 7 z 10 položek'", timeout=20)
    asked = b.js("[window.mostFlying, window.sent <= 6]")
    b.js("window.fetch = window.atOnce")
    check(last and asked == [1, True], "however fast the conditions change, one preview is asked for at a time, and the last one is shown", json.dumps([last, asked, b.js(under)], ensure_ascii=False))
    # of long values the count is in sight too, on a phone as well
    for at, long in enumerate(("{{ json.kind }}" + "x" * 80, "y" * 80)):
        b.js(f"(() => {{ const one = document.querySelectorAll('.settings-window .settings-condition input')[{at}]; one.value = {json.dumps(long)}; one.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    seen = []
    for width in (1024, 390):
        b.viewport(width, HEIGHT)
        seen.append(until(b, "(() => { const row = document.querySelector('[data-row-preview]'); const count = row?.querySelector('[data-counted]'); if (!count || !row.textContent.includes('xxx') || !row.textContent.includes('yyy')) return false;"
                             " const [outer, inner] = [row, count].map((one) => one.getBoundingClientRect()); return inner.height > 0 && inner.bottom <= outer.bottom + 1; })()"))
    b.viewport(WIDE, HEIGHT)
    check(seen == [True, True], "how many items meet a condition is in sight under a long sentence too", json.dumps(seen))

    # Switch: how many items go to each case, and with Other off how many nowhere
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=w]")
    cases = until(b, f"{under}.length === 2") and b.js(f"[...{under}, {words}(document.querySelector('[data-preview=other]'))]")
    check(cases == ["5 z 10 položek", "4 z 10 položek", "Nikam nepokračuje: 1 z 10 položek"], "Switch says how many items go to each case, and how many nowhere", json.dumps(cases, ensure_ascii=False))
    press(b, ".settings-window [data-param=cases] [data-rows-add]")
    added = until(b, "document.querySelectorAll('.settings-window [data-param=cases] select').length === 3") and b.js("[...document.querySelectorAll('.settings-window [data-param=cases] select')].at(-1).value")
    check(added == "equals", "a new case of Switch compares: its comparison stood blank, and a run was refused", json.dumps(added))

    # a single item whose text ends with the end of a line: that is seen, and that it fits no case (the owner, 29. 12.: "why do I get nothing?")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, ".editor-canvas [data-step=z]")
    loaded(b, "!!document.querySelector('.settings-window [data-items-view=schema]')")
    press(b, ".settings-window [data-items-view=schema]")
    said = f"[...document.querySelectorAll('.settings-window :is(.items-schema-sample, [data-preview], [data-row-preview])')].map({words})"
    nowhere = until(b, f"{said}.length === 3") and b.js(said)
    _both_themes_and_a_phone(b, "switch-of-one-item")
    b.js("(() => { const one = document.querySelector('#param-value'); one.value = '{{ json.said | replace(\"est\", \"\") }}'; one.dispatchEvent(new Event('change', {bubbles: true})); })()")
    here = until(b, "document.querySelector('.settings-window [data-row-preview=\"1\"]')") and b.js(said)
    check(nowhere == ["newest↵", "Výsledek: newest↵", "Položka nikam nepokračuje: neodpovídá žádnému případu."] and here == ["newest↵", "Výsledek: new↵", "Položka jde sem."],
          "the end of a line that a text ends with is seen and is no difference to a case; Switch says where a single item goes, or that it fits none", json.dumps([nowhere, here], ensure_ascii=False))
    errors.fresh(b)


ODD_WORDS = 'it\'s "a" & b?'  # a shell, a query, a JSON and an address each read something else in it


def _a_step_for_every_field(db):
    """A workflow with every step that takes a value of the one before, as often as it takes to show each of its fields once, and the data
    of that one pinned: a text with the end of a line behind it."""
    from sqlalchemy import select

    from flowyard import definitions, workflow_versions, workflows
    from flowyard.models import User
    from flowyard.nodes import BUILT_IN, REGISTRY
    from flowyard.runs import pins

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="A value into every field")
    steps, asked = [], []

    def row_of(columns):
        return {column["name"]: column.get("default") or next(iter(column.get("choices", ())), "") for column in columns}

    def filled(param):
        rows = {"pairs": [{"name": "x", "value": ""}], "conditions": [{"left": "", "operator": "equals", "right": ""}]}
        if param["kind"] == "rows":
            return param["default"] or [{**row_of(param["columns"]), **({"id": "1"} if param.get("ids") else {})}]
        return rows.get(param["kind"], "" if param["kind"] == "text" else param.get("default"))

    for kind in sorted(BUILT_IN):
        step = REGISTRY[kind]
        takes = [param for param in step.params if param["kind"] in ("text", "json", "pairs", "conditions", "rows", "number")]
        left = {param["name"]: param for param in takes} if not step.is_trigger() and "main" in step.inputs or kind in ("merge", "compare") else {}
        while left:
            when = next(iter(left.values())).get("shown_when") or {}
            params = {param["name"]: filled(param) for param in step.params} | {name: allowed[0] for name, allowed in (when[0] if isinstance(when, list) else when).items()}
            seen = [name for name, param in left.items() if definitions._shown(step, params, param.get("shown_when") or {})]
            assert seen, (kind, list(left))
            node = f"n{len(steps)}"
            steps.append({"id": node, "name": f"{kind} {len(steps)}", "type": kind, "type_version": step.type_version, "position": [240 * (len(steps) % 10), 130 * (len(steps) // 10 + 1)],
                          "params": params, "credentials": {}, "settings": {}})
            asked.append((node, kind, seen))
            left = {name: param for name, param in left.items() if name not in seen}
    data = {"id": "d", "name": "Data", "type": "code", "type_version": 1, "position": [240, 0], "params": {"mode": "each", "code": "return item;"}, "credentials": {}, "settings": {}}
    start = {**data, "id": "m", "name": "Start", "type": "manualTrigger", "position": [0, 0], "params": {}}
    edges = [{"from": "m", "output": "main", "to": "d", "input": "main"}] + [{"from": "d", "output": "main", "to": one["id"], "input": REGISTRY[one["type"]].inputs[0]} for one in steps]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={"engine_version": 1, "settings": {}, "nodes": [start, data, *steps], "edges": edges})
    pins.pin(db, owner, made.id, "d", {"main": [{"json": {"answer": ODD_WORDS + "\n"}}]})
    return made.id, asked


def a_value_goes_into_every_field_of_every_step(b):
    """The owner, 29. 12.: "check how values are put in from the step before as a whole, so that it does not come back elsewhere". Insert is
    pressed with the caret in each field there is; what stands there then is worked out, and has to be the words alone, as that field needs
    them: a name of a field, a word of a command, a parameter of a query… (plan 95), and for a number in its place (plan 96)."""
    from flowyard.engine.expressions import default_engine
    from flowyard.nodes import REGISTRY

    flow, asked = _in_the_database(_a_step_for_every_field)
    item = {"answer": ODD_WORDS + "\n"}
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === {len(asked) + 2}")
    wrong, count = [], 0

    def right(kind, param, takes_name, text):
        holds = param.get("holds")
        if takes_name:
            return text == "answer"
        if holds in ("sql", "mysql"):
            return text == "%s"
        if param.get("code") == "javascript":
            return text == "items[0].answer?.trim()"
        gives = default_engine.evaluate(json.loads(text) if param["kind"] == "json" else text, {"json": item, "items": [item]})
        if holds == "shell":
            return shlex.split(gives) == ["echo", ODD_WORDS]
        return (json.loads(gives) if holds in ("jql", "graphql") else gives) == (item["answer"] if holds == "exact" else ODD_WORDS)

    for node, kind, names in asked:
        open_step(b, f".editor-canvas [data-step={node}]")
        loaded(b, "!!document.querySelector('.settings-window [data-items-view=schema]')")
        press(b, ".settings-window [data-items-view=schema]")
        loaded(b, "!!document.querySelector('.settings-window [data-insert=answer]')")
        params = {param["name"]: param for param in REGISTRY[kind].params}
        found = b.js("""(async (names, commands, numbers) => {
            const fields = () => [...document.querySelectorAll('.settings-window [data-param]')].filter((one) => names.includes(one.dataset.param))
              .flatMap((one) => [...one.querySelectorAll('input[type=text], input:not([type]), textarea')].filter((field) => !field.readOnly && field.offsetParent));
            const found = [];
            for (let at = 0; at < fields().length; at += 1) {
              const field = fields()[at];
              field.focus();
              if (commands.includes(field.closest('[data-param]').dataset.param)) { // a value is no command itself
                field.value = 'echo ';
                field.dispatchEvent(new Event('input', {bubbles: true}));
                field.setSelectionRange(5, 5);
              } else if (numbers.includes(field.closest('[data-param]').dataset.param)) field.setSelectionRange(99, 99); // behind the number
              else field.select();
              document.querySelector('.settings-window [data-insert=answer]').click();
              await new Promise((done) => setTimeout(done, 60));
              found.push([field.closest('[data-param]').dataset.param, !!field.closest('[data-takes-names]'), fields()[at].value]);
            }
            return found;
        })(""" + json.dumps(names) + ", " + json.dumps([name for name in names if params[name].get("holds") == "shell"]) + ", "
                     + json.dumps([name for name in names if params[name]["kind"] == "number"]) + ")")
        count += len(found)
        for name, takes_name, text in found:
            try:
                fine = right(kind, params[name], takes_name, text)
            except Exception as error:  # noqa: BLE001 - said with the field it is of
                fine = False
                text = f"{text} ({type(error).__name__}: {error})"
            if not fine:
                wrong.append(f"{kind}.{name}: {text}")
        if {name for name, _takes_name, _text in found} != set(names):
            wrong.append(f"{kind}: no field of {sorted(set(names) - {name for name, _takes_name, _text in found})}")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
    check(count > 100 and not wrong, f"Insert puts a value of the step before into every field of every step as that field needs it ({count} fields of {len(asked)} windows)", "; ".join(wrong)[:3000])

    # what stands around the caret counts: a comment with an apostrophe opens no quotes; a program in quotes takes no value, and the window says so
    # under the field; one over a %s takes the place of its parameter; within an expression goes a part of it; the name dropped is a name
    def into(field, marked):
        return b.js("""(async (selector, marked) => {
            const field = document.querySelector(selector);
            const [start, end] = [marked.indexOf('¦'), marked.lastIndexOf('¦')];
            field.focus();
            field.value = marked.replaceAll('¦', '');
            for (const kind of ['input', 'change']) field.dispatchEvent(new Event(kind, {bubbles: true}));
            await new Promise((done) => setTimeout(done, 60));
            field.setSelectionRange(start, end > start ? end - 1 : start);
            document.querySelector('.settings-window [data-insert=answer]').click();
            await new Promise((done) => setTimeout(done, 120));
            return [field.value, document.querySelector('.settings-window [data-settings-notice]')?.closest('[data-param]')?.dataset.param ?? '',
              ...[...document.querySelectorAll('.settings-window [data-param=parameters] input')].map((one) => one.value)];
        })(""" + json.dumps(field) + ", " + json.dumps(marked) + ")")

    by_kind = {kind: node for node, kind, _names in asked}
    said = {}
    for kind, field, some in (("ssh", "command", ("# don't forget\necho \"Hello ¦\"", "sh -c 'ls ¦'", "ls {{ ¦ | upper }}", "ls {{ ¦ }}", "¦")),
                              ("postgres", "query", ("-- customer's\nSELECT 1 WHERE a LIKE '%%¦%%' AND b = 2", "SELECT 1 WHERE a = ¦%s¦", "SELECT \"¦\"",
                                                     "UPDATE t SET a = %s, b = %s WHERE c = ¦")),  # the second one has no row yet
                              ("jira", "jql", ('summary ~ "¦"',))):
        node = by_kind[kind] if kind != "jira" else next(one for one, which, names in asked if which == "jira" and "jql" in names)
        open_step(b, f".editor-canvas [data-step={node}]")
        loaded(b, "!!document.querySelector('.settings-window [data-insert=answer]')")
        b.js("""(async () => {
            const all = document.querySelector('#param-parameters_list');
            if (all) { all.value = ''; all.dispatchEvent(new Event('change', {bubbles: true})); }
            for (let row; (row = document.querySelector('.settings-window [data-param=parameters] [data-row-remove]'));) {
              row.click();
              await new Promise((done) => setTimeout(done, 60));
            }
        })()""")
        said[kind] = [into(f"#param-{field}", one) for one in some]
        if kind == "ssh":
            into("#param-command", "sh -c 'ls ¦'")
            _both_themes_and_a_phone(b, "insert-refused")
        b.key("Escape", "Escape", 27)
        loaded(b, "!document.querySelector('.settings-window')")
    value = "{{ json.answer | trim }}"
    check(said["ssh"] == [["# don't forget\necho \"Hello \"{{ json.answer | trim | shell_quote }}\"\"", ""], ["sh -c 'ls '", "command"], ["ls {{ json.answer | trim | upper }}", "command"],
                             ["ls {{ json.answer | trim | shell_quote }}", ""], ["", "command"]]
          and said["postgres"] == [["-- customer's\nSELECT 1 WHERE a LIKE %s AND b = 2", "query", f"%{value}%"], ["SELECT 1 WHERE a = %s", "query", value], ['SELECT ""', "query", value],
                                       ["UPDATE t SET a = %s, b = %s WHERE c = %s", "query", value, "", value]]
          and said["jira"] == [['summary ~ "{{ json.answer | trim | inside_quotes }}"', ""]],
          "a value goes only where it stays a value, and where it cannot the window says so under the field", json.dumps(said, ensure_ascii=False))
    errors.fresh(b)
    _a_command_in_the_background(b, by_kind)
    _a_number_of_an_earlier_step(b, by_kind)


def runs_that_go_on(b):
    """The owner, 30. 12.: the admin sees what runs now and turns one off; whoever may edit a workflow stops its run (plan 97)."""
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import Execution, User

    def made(db):
        owner = db.scalar(select(User).where(User.email == EMAIL))
        flow = workflows.create(db, owner, name="Long export")

        def step(node_id, kind, name, x, params=None):
            return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, 0], "params": params or {}, "credentials": {}, "settings": {}}

        nodes = [step("m", "manualTrigger", "Start", 0), step("w", "wait", "Wait for the export", 240, {"seconds": 300})]
        workflow_versions.save(db, owner, flow.id, target="uat", base_version=1, definition={
            "engine_version": 1, "settings": {}, "nodes": nodes, "edges": [{"from": "m", "output": "main", "to": "w", "input": "main"}]})
        return flow.id

    flow = _in_the_database(made)
    b.viewport(WIDE, HEIGHT)
    button = "document.querySelector('[data-run-button]')"
    says = f"[{button}.textContent.trim(), {button}.dataset.runStop !== undefined, {button}.disabled]"

    def pressed(*wanted):
        """The button of the bar, pressed; whether it says so then: its words, whether it stops the run, whether it is off."""
        press(b, "[data-run-button]")
        return until(b, f"JSON.stringify({says}) === JSON.stringify({json.dumps(wanted)})", timeout=20)

    def begin():
        return pressed("Zastavit", True, False)

    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    before = b.js(says)
    stops = begin()
    shoot(b, "editor-stops-its-run")
    ended = pressed("Spustit", False, False)
    check(before == ["Spustit", False, False] and stops and ended and "zastaven" in b.js("document.body.innerText").lower(),
          "Run is Stop as long as the run started here goes on", json.dumps([before, stops, ended, b.js(says)], ensure_ascii=False))

    def newest(db):
        return db.scalar(select(Execution).where(Execution.workflow_id == flow).order_by(Execution.id.desc()).limit(1))

    def deletes_it(db):  # as when a newer debug run of another tab takes its place
        run = newest(db)
        GONE_RUNS.append(run.id)
        db.delete(run)

    begin()
    _in_the_database(deletes_it)
    runs_again = until(b, f"JSON.stringify({says}) === JSON.stringify({json.dumps(['Spustit', False, False])})", timeout=10)
    told = b.js("document.querySelector('.editor-status').textContent")
    begin()
    running = _in_the_database(lambda db: newest(db).id)
    b.goto(base + f"/workflows/{flow}/editor?run={running}")
    loaded(b, "!!document.querySelector('[data-run-cancel]')")
    _in_the_database(deletes_it)
    view_told = until(b, "document.querySelector('.run-pane')?.textContent.includes('Už tu není') && !document.querySelector('[data-run-cancel]')", timeout=12)
    check(runs_again and "Už tu není" in told and view_told, "a run that was deleted meanwhile is followed no more, and Run is Run again",
          json.dumps([runs_again, told, view_told], ensure_ascii=False))
    errors.fresh(b)

    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    begin()
    b.goto(base + "/settings?section=runs")
    row = "[...document.querySelectorAll('[data-run-now]')].find((one) => one.textContent.includes('Long export'))"
    loaded(b, f"!!{row}")
    b.js("window.samePage = true")
    at_step = until(b, f"{row}?.textContent.includes('Wait for the export')", timeout=15)
    _both_themes_and_a_phone(b, "settings-running-now")
    b.phone(390, 844)
    no_step = b.js(f"(() => {{ const {{cells}} = {row}; cells[2].textContent = ''; return [cells[2].offsetHeight, cells[3].offsetHeight > 0]; }})()")
    b.desktop(WIDE, HEIGHT)
    check(no_step == [0, True], "a run that waits for a place is at no step, and on a phone there is no empty line for it", json.dumps(no_step))
    b.js(f"{row}.querySelector('[data-dialog]').focus()")
    opener = b.js("document.activeElement.dataset.dialog")
    b.js(f"window.pressed = {row}.querySelector('[data-dialog]'); getSelection().selectAllChildren({row}.querySelector('a'))")
    how_long = f"{row}.cells[3].textContent"
    first = b.js(how_long)
    went_on = until(b, f"{how_long} !== {json.dumps(first)}", timeout=15)  # it was asked for again meanwhile
    same = b.js(f"[window.pressed === {row}.querySelector('[data-dialog]') && {row}.cells.length === 6, getSelection().toString()]")
    b.js("document.querySelector('#field-keep_days').focus()")  # who types below the card is not disturbed
    typing = b.js(how_long)
    time.sleep(5)
    typed = b.js(f"{how_long} === {json.dumps(typing)}")
    b.js("document.activeElement.blur()")
    after_typing = until(b, f"{how_long} !== {json.dumps(typing)}", timeout=15)
    press(b, "[data-runs-follow]")
    stands = b.js(how_long)
    time.sleep(5)
    paused = b.js(f"{how_long} === {json.dumps(stands)}")
    press(b, "[data-runs-follow]")
    resumed = until(b, f"{how_long} !== {json.dumps(stands)}", timeout=15)
    check([went_on, same, typed, after_typing, paused, resumed] == [True, [True, "Long export"], True, True, True, True],
          "only what changed in the card is put in anew: a press on its way and chosen text stay; it rests while somebody types below, and when it is told to",
          json.dumps([went_on, same, typed, after_typing, paused, resumed], ensure_ascii=False))
    b.js(f"{row}.querySelector('[data-dialog]').focus()")
    time.sleep(4)
    kept = b.js("[document.activeElement.dataset.dialog, window.samePage === true]")
    press(b, f"[data-dialog='{opener}']")
    modal(b, opener)
    shoot(b, "settings-stop-a-run")
    submitted(b, f"dialog#{opener} .btn.danger")
    said = toast_text(b)
    gone = until(b, f"!{row}", timeout=15)
    check(at_step and kept == [opener, True] and said == "Běh se zastavuje." and gone and b.js("location.hash") == "#running-now",
          "an admin sees what runs now, at which step, and stops it; the card follows by itself and keeps the focus",
          json.dumps([at_step, kept, said, gone], ensure_ascii=False))
    errors.fresh(b)


def _a_command_in_the_background(b, by_kind):
    """The owner, 30. 12.: a tick shows when the command has a &; ticked, the wait is there, not ticked, it is not."""
    tick = "document.querySelector('.settings-window [data-param=command] [data-wait-for-all]')"
    state = (f"[document.querySelector('#param-command').value, {tick}?.checked ?? null, !!{tick} && !!document.getElementById({tick}.getAttribute('aria-describedby')),"
             f" !!{tick}?.disabled]")

    def typed(wanted):
        """Its text typed over what is in the field, as a person types it: the tick follows before the field is left."""
        b.js("(() => { const field = document.querySelector('#param-command'); field.focus(); field.select(); })()")
        b.type_text(wanted[0])
        until(b, f"JSON.stringify({state}) === JSON.stringify({json.dumps(wanted)})")
        return b.js(state)

    def ticked(wanted):
        press(b, ".settings-window [data-wait-for-all]")
        until(b, f"JSON.stringify({state}) === JSON.stringify({json.dumps(wanted)})")
        return b.js(state)

    open_step(b, f".editor-canvas [data-step={by_kind['ssh']}]")
    loaded(b, "!!document.querySelector('#param-command')")
    one, several = "./backup.sh > /dev/null 2>&1 &", "./a.sh & ./b.sh &"
    asked = [["./backup.sh > /dev/null 2>&1 && ls", None, False, False], [one, False, True, False], [f"{one} wait $!", True, True, False], [one, False, True, False],
             [several, False, True, False], [f"{several} wait", True, True, False], ["ls", None, False, False], [f"{one}\nif wait $!; then ls; fi", True, True, True],
             [f"{one} echo {{{{ json.name }}", None, False, False], [f"({one})", False, True, True]]
    said = [typed(asked[0]), typed(asked[1]), ticked(asked[2]), ticked(asked[3]), typed(asked[4]), ticked(asked[5]), *map(typed, asked[6:])]
    check(said == asked, "a command that leaves something in the background has a tick that puts the wait at its end and takes it away", json.dumps(said, ensure_ascii=False))
    middle, stops = f"{several} wait $!; ./start.sh", "set -e\n./a.sh &\nfor host in web1 web2; do ./copy.sh $host; done"
    asked = [[f"{one} wait; ./start.sh", True, True, True], [middle, False, True, False], [f"{middle} && wait", True, True, False], [middle, False, True, False],
             [stops, False, True, False], [f"{stops}; wait $!", True, True, False]]
    said = [typed(asked[0]), typed(asked[1]), ticked(asked[2]), ticked(asked[3]), typed(asked[4]), ticked(asked[5])]
    check(said == asked, "a wait written by hand before the end stays as it is, and a script with set -e still stops at a failure (the owner, 30. 12.)",
          json.dumps(said, ensure_ascii=False))
    typed(asked[1])
    ticked(asked[2])
    _both_themes_and_a_phone(b, "wait-for-the-whole-command")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    errors.fresh(b)


def _a_number_of_an_earlier_step(b, by_kind):
    """The owner, 30. 12.: a value of an earlier step into Wait, Limit and time limits too (plan 96)."""
    state = """(() => { const at = document.querySelector('.settings-window [data-param=seconds]');
        return [at.querySelector('input').value, at.querySelector('input').inputMode, at.querySelector('#problem-seconds')?.textContent.trim() ?? '',
          at.querySelector('[data-preview]')?.textContent.trim() ?? '']; })()"""

    def typed(wanted, text, drop=None):
        """What stands in Wait's field once `text` is typed there (`drop`: dropped where its ¦ is), its keys on a phone, its problem and its preview."""
        b.js("""((text, drop) => {
            const field = document.querySelector('#param-seconds');
            const place = text.indexOf('¦');
            field.focus();
            field.value = text.replace('¦', drop ?? '');
            if (drop) field.setSelectionRange(place, place + drop.length);
            field.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: drop ? 'insertFromDrop' : 'insertText'}));
            field.dispatchEvent(new Event('change', {bubbles: true}));
        })(""" + json.dumps(text) + ", " + json.dumps(drop) + ")")
        until(b, f"JSON.stringify({state}) === JSON.stringify({json.dumps(wanted)})")
        return b.js(state)

    open_step(b, f".editor-canvas [data-step={by_kind['wait']}]")
    loaded(b, "!!document.querySelector('.settings-window [data-insert=answer]')")
    outside = "Počkat jde 0 až 300 sekund."
    worked_out = [["{{ json.answer | length * 2 }}", "", "", f"Výsledek: {2 * (len(ODD_WORDS) + 1)}"], "{{ json.answer | length * 2 }}"]
    asked = ([["2.5", "decimal", "", ""], "2,5"], [["10000", "decimal", outside, ""], "10 000"],
             [["soon", "decimal", "Tohle není číslo.", ""], "soon"],
             [["5{{ json.answer }}", "", "Napiš číslo, nebo jednu hodnotu, třeba {{ json.seconds }}.", ""], "5{{ json.answer }}"],
             [["{{ json.answer | length * 60 }}", "", "", outside], "{{ json.answer | length * 60 }}"], worked_out,
             [["{{ json.answer }}", "", "", f"„{ODD_WORDS}\n“ není číslo."], "5¦", "{{ json.answer }}"],
             [["{{ 2 * json.answer | length }}", "", "", f"Výsledek: {2 * (len(ODD_WORDS) + 1)}"], "{{ 2 * ¦ | length }}", "{{ json.answer }}"], [["30", "decimal", "", ""], "30"])
    said = [typed(*one) for one in asked]
    check(said == [wanted for wanted, *_typed in asked],
          "a number's field takes a number as people write it or one expression, and says what that gives, or why the step does not take it",
          json.dumps(said, ensure_ascii=False))
    typed(*worked_out)
    _both_themes_and_a_phone(b, "a-number-worked-out")
    # one with a brace too few: the window closed, nobody said anything and the step waited its 5 seconds (review of plan 96)
    typed(["{{ json.answer | length }", "", "Napiš číslo, nebo jednu hodnotu, třeba {{ json.seconds }}.", ""], "{{ json.answer | length }")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    marked = until(b, f"!!document.querySelector('.editor-canvas [data-step={by_kind['wait']}] .step-problem, .editor-canvas [data-step={by_kind['wait']}][data-problem]')")
    open_step(b, f".editor-canvas [data-step={by_kind['wait']}]")
    loaded(b, "!!document.querySelector('#param-seconds')")
    kept = b.js(state)
    check(kept[0] == "{{ json.answer | length }" and kept[2].startswith("Napiš číslo"), "a number with a typo stays in its field when its window closes", json.dumps([marked, kept], ensure_ascii=False))
    typed(["30", "decimal", "", ""], "30")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    open_step(b, f".editor-canvas [data-step={by_kind['respondToWebhook']}]")
    loaded(b, "!!document.querySelector('.settings-window [data-insert=answer]')")
    before = b.js("document.querySelector('#param-code').value")
    b.js("document.querySelector('.settings-window [data-insert=answer]').click()")
    until(b, "document.activeElement.closest('[data-param]')")
    after = b.js("[document.querySelector('#param-code').value, document.activeElement.closest('[data-param]')?.dataset.param]")
    check(after[0] == before and after[1] not in (None, "code"), "Insert takes a text before a number where nobody clicked into a field",
          json.dumps([before, after]))
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    errors.fresh(b)


def _a_backup_ends_while_the_page_waits(b):
    """One that takes longer: the page says Running and waits for the end by itself; what is typed and the place on the page stay,
    and nothing changes under an open dialog."""
    from flowyard import tasks
    from flowyard.config import load_settings
    from flowyard.db import Database
    from flowyard.models import utcnow
    from flowyard.task_jobs import Tools

    settings = load_settings()
    database = Database(settings.database_url)
    backups = "document.querySelectorAll('[data-backup]').length"
    running = "!!document.querySelector('[data-task=backup] [data-task-running]')"
    said = "[...document.querySelectorAll('[data-toast] .toast-text')].map((one) => one.textContent)"
    try:
        tasks.claim(database, "backup", "walk:1:1", utcnow())
        b.goto(base + "/settings?section=tasks&saved=task_started")
        loaded(b, running)
        before = b.js(f"[{backups}, document.querySelector('[data-task=backup] [data-task-run]').disabled]")
        shoot(b, "settings-tasks-running")  # before the place is taken: a picture makes the window as tall as the page
        # the pointer on "The task started" keeps it there: how it ended takes its place all the same
        b.js("(() => { window.sameWindow = true; const keep = document.querySelector('[data-task=backup] input[name=keep]');"
             " keep.value = '17'; keep.dispatchEvent(new Event('input', {bubbles: true})); window.scrollTo(0, 300);"
             " document.querySelector('[data-toast]').dispatchEvent(new MouseEvent('mouseenter')); })()")
        place = b.js("window.scrollY")
        time.sleep(2.5)  # it has asked, and it still runs
        waits = b.js(running)
        tasks._execute(database, settings, "backup", "walk:1:1", Tools())
        ended = until(b, f"!{running} && {backups} === {before[0] + 1} && {said}.length === 1", timeout=20)
        after = b.js("[window.sameWindow === true, document.querySelector('[data-task=backup] input[name=keep]').value,"
                     f" document.querySelector('[data-task=backup] [data-task-run]').disabled, window.scrollY, ...{said}]")
        shoot(b, "settings-tasks-ended")
        check(before[1] is True and waits and ended and after[:3] == [True, "17", False] and abs(after[3] - place) <= 2
              and len(after) == 5 and "Záloha: hotovo." in after[4],
              "a task's card and the backups say how it ended without a reload; what is typed and the place stay (the owner, 28. 12.)",
              json.dumps([before, waits, ended, place, after], ensure_ascii=False))
        tasks.claim(database, "backup", "walk:1:2", utcnow())
        b.goto(base + "/settings?section=tasks")
        loaded(b, running)
        press(b, "[data-backup] [data-dialog]")
        loaded(b, "!!document.querySelector('dialog[open]')")
        tasks._execute(database, settings, "backup", "walk:1:2", Tools())
        time.sleep(3)
        under = b.js(f"[{running}, {backups}, !!document.querySelector('dialog[open]')]")
        opener = b.js("document.querySelector('[data-backup] [data-dialog]').dataset.dialog")
        b.key("Escape", "Escape", 27)
        closed = until(b, f"!{running} && {backups} === {before[0] + 2}", timeout=10)
        focus = b.js("(document.activeElement || {dataset: {}}).dataset.dialog")
        check(under == [True, before[0] + 1, True] and closed and focus == opener,
              "a task that ends under an open dialog is shown once it is closed, and the focus stays at the dialog's button",
              json.dumps([under, closed, focus, opener]))
    finally:
        database.dispose()


def _a_toast_over_another(b):
    """All toasts stand at the same place: a new one covers an error, which waits under it, and takes the place of the others."""
    b.js("""["success", "error", "info"].forEach((level) => {
      const made = document.createElement("template");
      made.innerHTML = `<div class="toast toast-${level}" data-toast data-level="${level}"><p class="toast-text">${level}</p>
        <button type="button" class="toast-close" data-toast-close hidden>x</button></div><div class="sr-only" data-toast-announce></div>`;
      window.flowyard.showToast(made);
    })""")
    shown = "[...document.querySelectorAll('[data-toast]')].map((one) => one.dataset.level).join()"
    seen = ("(() => { const box = document.querySelector('[data-toast]').getBoundingClientRect();"
            " return document.elementFromPoint(box.left + box.width / 2, box.top + 20).closest('[data-toast]').dataset.level; })()")
    both = until(b, f"{shown} === 'error,info'")
    first = b.js(seen)
    press(b, "[data-toast][data-level=info] [data-toast-close]")
    left = until(b, f"{shown} === 'error'")
    check(both and first == "info" and left and b.js(seen) == "error",
          "a toast that comes while others are shown is over them, and an error waits under it", json.dumps([both, first, left]))


def tasks_and_backups(b):
    """Plan 30, Task 5: Back up now makes a backup, listed with Download and Restore…; Restore's dialog asks for a
    tick first (the restore itself, which restarts the server, is in tests/test_backups.py)."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=tasks")
    loaded(b, "!!document.querySelector('[data-task-run]')")
    press(b, "[data-task-run]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    # shown by the page itself, as soon as it is made (the owner, 28. 12.: it had to be loaded again by hand)
    listed = until(b, "!!document.querySelector('[data-backup]') && !!document.querySelector('[data-task=backup] [data-task-last] .badge-ok')", timeout=30)
    _a_backup_ends_while_the_page_waits(b)
    b.goto(base + "/settings?section=tasks")
    loaded(b, "!!document.querySelector('[data-task-run]')")
    _a_toast_over_another(b)
    gaps = b.js("[...document.querySelectorAll('[data-backup]')].map((row) => [...row.cells].map((cell) => cell.getBoundingClientRect())"
                ".some((cell, at, all) => at && (Math.abs(cell.left - all[at - 1].right) > 1 || Math.abs(cell.bottom - all[0].bottom) > 0.5)))")
    check(len(gaps) == 3 and not any(gaps), "the line between two backups is whole: the cells of a row stand side by side", json.dumps(gaps))
    # only the fields of its "how often" (the review of the GUI, 4. 12.): a backup every day shows no hours
    folded = b.js("document.querySelector('[data-task=backup] [data-shown-for=hours]').hidden"
                  " && !document.querySelector('[data-task=backup] [data-shown-for~=day]').hidden")
    _both_themes_and_a_phone(b, "settings-tasks")
    b.phone(390, 844)
    outside = b.js("[document.documentElement.scrollWidth > 390, ...[...document.querySelectorAll('[data-backup] a, [data-backup] button')]"
                   ".filter((one) => one.getBoundingClientRect().right > 390).map((one) => one.textContent.trim())]")
    b.desktop(WIDE, HEIGHT)
    check(outside == [False], "on a phone Download and Restore of a backup are on the screen (audit of 24. 12.)", json.dumps(outside))
    moved = [moved_after_saving(b, "/settings?section=tasks", f"/settings/tasks/{task}") for task in ("trash", "ldap_accounts")]
    flow = _in_the_database(_a_flow_with_code_and_akamai)
    moved.append(moved_after_saving(b, f"/workflows/{flow}", f"/workflows/{flow}"))
    check(all(abs(one) <= 2 for one in moved), "after Save the page stays where it was, also when a script folds fields "
          "away or draws the flow above (audit of 24. 12.)", json.dumps(moved))
    b.goto(base + "/settings?section=tasks")
    loaded(b, "!!document.querySelector('[data-task-run]')")
    # a wrong value under another "how often" stopped Save without a word (audit of 24. 12.)
    how = ("(() => {{ const s = document.querySelector('[data-task=update_check] select[name=every]'); s.value = '{}';"
           " s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    b.js(how.format("days"))
    b.js("document.querySelector('[data-task=update_check] input[name=days]').value = '1'")
    for every in ("week", "day"):
        b.js(how.format(every) + "; window.before = true")
        press(b, "[data-task=update_check] form .form-actions button[type=submit]")
        # whole: the page goes to its place after a save once its script runs, and a press before that lands elsewhere
        listed = until(b, "!window.before && document.readyState === 'complete' && !!document.querySelector('[data-toast]')", timeout=10) and listed
    press(b, "[data-backups] [data-dialog^='restore-']")
    asked = until(b, "!!document.querySelector('dialog[open] input[name=confirm]')", timeout=5)
    shoot(b, "settings-tasks-restore")
    b.key("Escape", "Escape", 27)
    check(listed and asked and folded, "Back up now makes a backup listed in Settings → Tasks and backups; Restore asks "
                                       "first (plan 30); a schedule shows its own fields", json.dumps([listed, asked, folded]))
    errors.fresh(b)


def notifications_in_settings(b):
    """Plan 31: Settings → Notifications has a card for each channel and each of the instance's own troubles, with
    its variables."""
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=notifications")
    loaded(b, "!!document.querySelector('[data-channel=ntfy]')")
    cards = b.js("[document.querySelectorAll('[data-channel]').length, document.querySelectorAll('[data-event]').length]")
    _both_themes_and_a_phone(b, "settings-notifications")
    check(cards == [4, 8], "Settings → Notifications: four channels and eight of the instance's troubles (plans 31, 55, 98)",
          json.dumps(cards))
    # plan 55: the limits of a full disk and a slow database on their cards, saved with the card
    limits = ("[...document.querySelectorAll('[data-event=disk] input[name^=disk_], [data-event=database] input[name^=db_]')]"
              ".map(e => e.name + '=' + e.value)")
    shown = b.js(limits)
    fill(b, "[data-event=database] input[name=db_seconds]", "3,5")
    press(b, "[data-event=database] form .form-actions button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    saved = b.js(limits)
    check(shown == ["disk_percent=10", "disk_gb=2", "db_seconds=2", "db_probes=3"]
          and "db_seconds=3.5" in saved, "the cards of a full disk and a slow database show their limits, and a "
          "limit saved stays (plan 55)", json.dumps([shown, saved]))
    fill(b, "[data-event=database] input[name=db_seconds]", "2")
    press(b, "[data-event=database] form .form-actions button[type=submit]")
    loaded(b, "!!document.querySelector('[data-toast]')")
    errors.fresh(b)


def _a_flow_asking_ai(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Ask a model")
    start = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
             "credentials": {}, "settings": {}}
    ask = {"id": "a", "name": "Ask", "type": "ai", "type_version": 1, "position": [280, 0],
           "params": {"model": "claude-sonnet-5-5", "prompt": "Sort {{ json.text }}", "answer": "data", "fields": []},
           "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, ask],
        "edges": [{"from": "m", "output": "main", "to": "a", "input": "main"}]})
    return made.id


def the_fields_of_an_ai_s_data(b):
    """Plan 32, Task 3: the step AI's window takes the fields of its data (a name, a type, what it means)."""
    flow = _in_the_database(_a_flow_asking_ai)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas [data-step=a]")
    loaded(b, "!!document.querySelector('.settings-window [data-data-field-add]')")
    press(b, ".settings-window [data-data-field-add]")
    added = until(b, "document.querySelectorAll('.settings-window [data-data-field]').length === 1", timeout=5)
    b.js("(() => { const name = document.querySelector('.settings-window [data-data-field] input');"
         " name.value = 'Due date'; name.dispatchEvent(new Event('change')); })()")
    named = until(b, "document.querySelector('.settings-window [data-data-field] input').value === 'Due_date'",
                  timeout=5)
    _both_themes_and_a_phone(b, "ai-data-fields")
    b.key("Escape", "Escape", 27)
    check(added and named, "the step AI takes the fields of its data, a name as the server takes it (plan 32)",
          json.dumps([added, named]))
    errors.fresh(b)


def a_step_turned_off_from_its_bar(b):
    """The owner, 4. 12.: a pointer over a step shows its bar (Run to this step, Turn off, Edit) without a click; Turn
    off fades the step and labels it, Turn on brings it back, and Undo takes a change back. The bar over several chosen
    steps turns them on and off, never a start among them (7. 12.)."""
    flow = _in_the_database(_a_flow_asking_ai)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    where = b.js("(() => { const r = document.querySelector('.editor-canvas [data-step=a]').getBoundingClientRect();"
                 " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    b.mouse("mouseMoved", *where)
    shown = until(b, "!!document.querySelector('[data-step-switch]') && !!document.querySelector('[data-step-run-to]')"
                     " && !document.querySelector('.editor-canvas [data-step=a].step-selected')", timeout=5)
    look(b, "a step's bar on a pointer over it", "step-bar-hover", b.js("document.documentElement.dataset.theme"), WIDE)
    press(b, "[data-step-switch]")
    off = until(b, "!!document.querySelector('.editor-canvas [data-step=a][data-off]')", timeout=5)
    look(b, "a step turned off", "step-off", b.js("document.documentElement.dataset.theme"), WIDE)
    b.mouse("mouseMoved", where[0], where[1] + 200)  # away first: a move to the same point enters nothing
    b.mouse("mouseMoved", *where)
    until(b, "!!document.querySelector('[data-step-switch]')", timeout=5)
    press(b, "[data-step-switch]")
    on = until(b, "!document.querySelector('.editor-canvas [data-step=a][data-off]')", timeout=5)
    b.key("z", "KeyZ", 90, modifiers=2)
    undone = until(b, "!!document.querySelector('.editor-canvas [data-step=a][data-off]')", timeout=5)
    b.mouse("mouseMoved", *where)  # Remove from the bar (the owner, 4. 12.): the step goes, Undo brings it back
    until(b, "!!document.querySelector('[data-step-remove]')", timeout=5)
    press(b, "[data-step-remove]")
    removed = until(b, f"{STEPS} === 1", timeout=5)
    b.key("z", "KeyZ", 90, modifiers=2)
    back = until(b, f"{STEPS} === 2", timeout=5)
    start = b.js("(() => { const r = document.querySelector('.editor-canvas [data-step=m]').getBoundingClientRect();"
                 " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    b.mouse("mouseMoved", *start)  # a start step is never turned off (review C1)
    no_switch = until(b, "!!document.querySelector('[data-step-run-to]') && !document.querySelector('[data-step-switch]')",
                      timeout=5)
    b.mouse("mouseMoved", 5, 5)
    b.js("new Promise((done) => setTimeout(done, 400))")
    b.click(".editor-canvas [data-step=m]")
    b.command("Input.dispatchKeyEvent", type="rawKeyDown", key="Control", code="ControlLeft", windowsVirtualKeyCode=17,
              nativeVirtualKeyCode=17, modifiers=2)  # Ctrl held: a second step chosen too
    b.click(".editor-canvas [data-step=a]")
    b.command("Input.dispatchKeyEvent", type="keyUp", key="Control", code="ControlLeft", windowsVirtualKeyCode=17,
              nativeVirtualKeyCode=17)
    b.mouse("mouseMoved", 5, 5)
    b.js("new Promise((done) => setTimeout(done, 400))")
    bars = b.js("document.querySelectorAll('.step-toolbar').length")  # two chosen: no bar on each (review I1)
    turned_off = "[...document.querySelectorAll('.editor-canvas [data-step][data-off]')].map((one) => one.dataset.step).join()"
    together = []
    for wanted in ("", "a"):  # it is off since the undo above
        press(b, "[data-selection-switch]")
        together.append(until(b, f"{turned_off} === '{wanted}'", timeout=5))
    check(all(together), "the bar over the chosen steps turns them on and off, but the start (the owner, 7. 12.)",
          json.dumps(together))
    check(shown and off and on and undone and no_switch and bars <= 1 and removed and back,
          "a pointer over a step shows its bar; Turn off and on, and Undo, work; a start step has no Turn off; "
          "two steps chosen show no bar each; Remove and Undo (the owner, 4. 12.)",
          json.dumps([shown, off, on, undone, no_switch, bars, removed, back]))
    errors.fresh(b)


def a_forgotten_password(b):
    """Spec 2026-12-03-flowyard-invitations-and-forgotten-password-design.md: with the mail server set, the sign-in page
    offers a forgotten password; its answer says nothing of the account; a link that no longer works says so."""
    other = _fresh_browser()
    other.goto(base + "/login")
    loaded(other, "!!document.querySelector('form[action=\"/login\"]')")
    offered = other.js("!!document.querySelector('a[href=\"/password/forgot\"]')")
    press(other, "a[href='/password/forgot']")
    loaded(other, "location.pathname === '/password/forgot'")
    _both_themes_and_a_phone(other, "password-forgot")
    fill(other, "#field-email", "nobody@example.com")
    submitted(other, "form[action='/password/forgot'] button[type=submit]")
    said = toast_text(other)
    other.goto(base + "/password/set?token=no-such-link")
    loaded(other, "!!document.querySelector('a[href=\"/password/forgot\"]')")
    gone = other.js("document.querySelector('main h1').textContent.trim()")
    _both_themes_and_a_phone(other, "password-link-gone")
    check(offered and said == "Pokud tu je účet s tímto e-mailem, poslali jsme mu zprávu."
          and gone == "Nastav si heslo",
          "a forgotten password from the sign-in page, its answer the same for all, a dead link says so (3. 12.)",
          json.dumps([offered, said, gone], ensure_ascii=False))


def the_days_of_a_schedule_are_ticked(b):
    """TODO, 3. 12.: Schedule's chosen days are boxes, not a text to type; a definition's "wed, mon" shows Monday
    and Wednesday ticked, and a box ticked keeps the days in the week's order."""
    flow = _in_the_database(_a_flow_on_days)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    attribution = b.js("!!document.querySelector('.vue-flow__attribution')")
    check(not attribution, "the canvas has no link of its library in the Tab order (TODO; credited in NOTICE)",
          json.dumps(attribution))
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('[data-choices=custom_days]')")
    boxes = "[...document.querySelectorAll('[data-choices=custom_days] input[type=checkbox]')]"
    before = b.js(f"{boxes}.map(box => [box.closest('label').textContent.trim(), box.checked])")
    b.js(f"{boxes}[4].click()")
    loaded(b, f"{boxes}[4].checked")
    after = b.js(f"{boxes}.filter(box => box.checked).map(box => box.value)")
    legend = b.js("document.querySelector('[data-choices=custom_days] legend').textContent.trim()")
    visible = ("['mode', 'every', 'unit', 'at', 'days', 'custom_days', 'uat_too'].filter(name => "
               "document.querySelector(`.settings-window [data-param=${name}]`)?.offsetParent)")
    at_a_time = b.js(visible)
    # the box of a switch and its words share their middle (the owner, 3. 12.: the box sat higher)
    middles = b.js("(() => { const line = document.querySelector('.settings-window [data-param=uat_too] .check-line');"
                   " const middle = e => { const r = e.getBoundingClientRect(); return r.top + r.height / 2; };"
                   " return [middle(line.querySelector('input')), middle(line.querySelector('span')),"
                   " getComputedStyle(line).fontWeight]; })()")
    _both_themes_and_a_phone(b, "schedule-days")
    choose_in_window = ("(name, value) => { const s = document.querySelector(`#param-${name}`); s.value = value; "
                        "s.dispatchEvent(new Event('change', {bubbles: true})); }")
    b.js(f"({choose_in_window})('days', 'every_day')")
    loaded(b, "!document.querySelector('.settings-window [data-param=custom_days]').offsetParent")
    every_day = b.js(visible)
    b.js(f"({choose_in_window})('mode', 'every')")
    loaded(b, "!!document.querySelector('.settings-window [data-param=every]').offsetParent")
    every_while = b.js(visible)
    b.key("Escape", "Escape", 27)
    check([day for day, ticked in before if ticked] == ["Pondělí", "Středa"] and len(before) == 7
          and after == ["mon", "wed", "fri"] and legend == "Vybrané dny",
          "Schedule's chosen days are boxes of the week, those of the definition ticked (TODO, 3. 12.)",
          json.dumps([before, after, legend], ensure_ascii=False))
    check(at_a_time == ["mode", "at", "days", "custom_days", "uat_too"]
          and every_day == ["mode", "at", "days", "uat_too"] and every_while == ["mode", "every", "unit", "uat_too"],
          "Schedule's window shows only the fields of the choices made (the owner, 3. 12.)",
          json.dumps([at_a_time, every_day, every_while]))
    check(abs(middles[0] - middles[1]) <= 1.5 and middles[2] == "400",
          "a switch's box and its words share their middle in a step's window (the owner, 3. 12.)", json.dumps(middles))
    errors.fresh(b)


def _a_flow_by_cron(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="By a cron")
    plan = {"id": "p", "name": "Plan", "type": "scheduleTrigger", "type_version": 1, "position": [0, 0],
            "params": {"mode": "cron", "cron": "0 8 * * *"}, "credentials": {}, "settings": {}}
    nothing = {"id": "n", "name": "Next", "type": "noOp", "type_version": 1, "position": [280, 0], "params": {},
               "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [plan, nothing],
        "edges": [{"from": "p", "output": "main", "to": "n", "input": "main"}]})
    return made.id


def a_schedule_is_built_by_clicking_a_cron(b):
    """Plan 63 (the owner, 8. 12.): Schedule's cron built by clicking five rows of buttons kept in step with the text,
    the rule in words right under it and the next five runs, both from the server."""
    flow = _in_the_database(_a_flow_by_cron)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas .vue-flow__node:nth-of-type(1)")
    loaded(b, "!!document.querySelector('[data-cron-text]')")
    typed = ("(text) => { const e = document.querySelector('[data-cron-text]'); e.value = text; "
             "e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }")
    pressed = ("(row) => [...document.querySelectorAll(`[data-cron-row=${row}] [data-cron-value][aria-pressed=true]`)]"
               ".map(e => e.dataset.cronValue)")
    cron_text = "document.querySelector('[data-cron-text]').value"
    said = "Každou minutu od 7:00 do 18:59, ve dnech pondělí až pátek."
    b.js(f"({typed})('* 7-18 * * 1-5')")
    loaded(b, f"document.querySelector('[data-cron-says]').textContent.trim() === {json.dumps(said)}")
    hours, weekdays = b.js(f"({pressed})('hour')"), b.js(f"({pressed})('weekday')")
    runs = b.js("document.querySelectorAll('[data-cron-runs] li').length")
    under = b.js("(() => { const box = s => document.querySelector(s).getBoundingClientRect(); "
                 "return box('[data-cron-says]').top >= box('[data-cron-text]').bottom "
                 "&& box('[data-cron-says]').bottom <= box('[data-cron-row=minute]').top; })()")
    told = b.js("document.querySelector('[data-cron-text]').getAttribute('aria-describedby').split(' ')"
                ".map(id => document.getElementById(id)?.textContent.trim())")  # what a screen reader says of the field
    check(hours == [str(hour) for hour in range(7, 19)] and weekdays == ["1", "2", "3", "4", "5"] and runs == 5 and under
          and said in told and len(told) == 2 and all(told),
          "a cron typed lights its buttons, its rule is said in words right under it, and five next runs follow; the field "
          "is told with its hint (plan 63)", json.dumps([hours, weekdays, runs, under, told]))
    press(b, "[data-cron-quick='15']")
    loaded(b, f"{cron_text} === '*/15 7-18 * * 1-5'")
    press(b, "[data-cron-row=weekday] [data-cron-value='6']")
    loaded(b, f"{cron_text} === '*/15 7-18 * * 1-6'")
    clicked = b.js(cron_text)
    b.js(f"({typed})('*/')")
    loaded(b, "!!document.querySelector('[data-cron-error]')")
    half = b.js(f"[{cron_text}, [...document.querySelectorAll('[data-cron-value]')].every(e => e.matches(':disabled')),"
                " document.querySelector('[data-cron-says]').textContent.trim()]")
    check(clicked == "*/15 7-18 * * 1-6" and half == ["*/", True, ""],
          "a click writes the cron in its shortest form; a half-typed text stays as typed, said wrong, its buttons "
          "wait (plan 63)", json.dumps([clicked, half]))
    b.js(f"({typed})('0 8 1 * 1')")
    loaded(b, "!!document.querySelector('[data-cron-either]')")
    folds = b.js("['month', 'day'].map(row => document.querySelector(`[data-cron-row=${row}]`).closest('details').open)")
    names = b.js("[...document.querySelectorAll('[data-cron-row=weekday] [data-cron-value]')].map(e => e.textContent.trim())")
    b.js("document.querySelector('[data-cron-row=weekday] [data-cron-value=\"2\"]').focus()")
    b.key(" ", "Space", 32)
    loaded(b, f"{cron_text} === '0 8 1 * 1,2'")
    check(folds == [False, True] and names == ["Po", "Út", "St", "Čt", "Pá", "So", "Ne"],
          "both day parts chosen say that either runs; months stay folded while every; the days of the week read "
          "Monday first and Space presses one (plan 63)", json.dumps([folds, names], ensure_ascii=False))
    _both_themes_and_a_phone(b, "schedule-cron")
    b.viewport(PHONE, HEIGHT)
    phone = b.js("[Math.min(...[...document.querySelectorAll('[data-cron-value]')].filter(e => e.offsetParent)"
                 ".map(e => e.getBoundingClientRect().height)), document.querySelector('[data-cron-row=minute]')"
                 ".getBoundingClientRect().right <= window.innerWidth]")
    b.viewport(WIDE, HEIGHT)
    b.js(f"({typed})('0 8 * * *')")
    loaded(b, f"{cron_text} === '0 8 * * *' && !document.querySelector('[data-cron-row=hour] [data-cron-value]:disabled')")
    hour = "[data-cron-row=hour] [data-cron-value='{}']"
    b.js(f"document.querySelector({json.dumps(hour.format(5))}).scrollIntoView({{block: 'center'}})")
    b.drag(b.centre(hour.format(5)), b.centre(hour.format(7)))
    loaded(b, f"{cron_text} === '0 5-8 * * *'")
    # a drag that ends on another button must not swallow the next press of a key (review of plan 63, M2)
    b.js("document.querySelector('[data-cron-row=weekday] [data-cron-value=\"1\"]').focus()")
    b.key(" ", "Space", 32)
    loaded(b, f"{cron_text} === '0 5-8 * * 1'")
    b.key(" ", "Space", 32)
    loaded(b, f"{cron_text} === '0 5-8 * * *'")
    dragged = b.js(cron_text)
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('[data-cron-text]')")
    card = b.js("document.querySelector('.editor-canvas .vue-flow__node:nth-of-type(1) .step-kind').textContent.trim()")
    check(phone[0] >= 32 and phone[1] and dragged == "0 5-8 * * *" and card == "Plán: 0 5-8 * * *",
          "on a phone the cron's buttons are 32 px high at least and the minutes fit the window; a mouse drag over hours "
          "chooses them all; the canvas shows the cron on the step (plan 63)",
          json.dumps([phone, dragged, card], ensure_ascii=False))
    errors.fresh(b)


def _a_flow_of_jira(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Jira's events")
    event = {"id": "e", "name": "Jira", "type": "jiraTrigger", "type_version": 1, "position": [0, 0],
             "params": {"path": "jira-walk", "events": "jira:issue_created, comment_created", "jql": "project = ACME"},
             "credentials": {}, "settings": {}}
    act = {"id": "j", "name": "Comment", "type": "jira", "type_version": 1, "position": [300, 0],
           "params": {"what": "issue", "issue_operation": "create"}, "credentials": {}, "settings": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [event, act],
        "edges": [{"from": "e", "output": "main", "to": "j", "input": "main"}]})
    workflows.switch(db, owner, made.id, uat=True)
    return made.id


def _reconcile_jira_once():
    """One pass of Jira's webhooks on the server's database, as its thread would (every 30 s)."""
    from flowyard.config import load_settings
    from flowyard.db import Database
    from flowyard.runs import jira_hooks
    from flowyard.secret_box import SecretBox

    settings = load_settings()
    database = Database(settings.database_url)
    try:
        jira_hooks.reconcile(database, box=SecretBox(settings.encryption_key), public_origin=base)
    finally:
        database.dispose()


def jira_steps_in_the_editor(b):
    """Plan 70 (the owner, 8. 12.): the step Jira: event's window says how its webhook stands in each environment and,
    to set it up by hand, the address Jira calls with the step's token and the events to tick; the step Jira's window
    shows only the fields of the operation chosen."""
    flow = _in_the_database(_a_flow_of_jira)
    _reconcile_jira_once()
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 2")
    open_step(b, ".editor-canvas .vue-flow__node[data-id=e]")
    loaded(b, "!!document.querySelector('[data-jira-hook-row=uat][data-state=manual] input')")
    rows = b.js("Object.fromEntries([...document.querySelectorAll('[data-jira-hook-row]')]"
                ".map(e => [e.dataset.jiraHookRow, e.dataset.state]))")
    address = b.js("document.querySelector('[data-jira-hook-row=uat] input').value")
    told = b.js("document.querySelector('[data-jira-hook-row=uat]').innerText")
    _both_themes_and_a_phone(b, "jira-event")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('[data-jira-hook]')")
    check(rows == {"production": "off", "uat": "manual"} and address.startswith(f"{base}/webhook-uat/jira-walk?token=fy_wh_")
          and "Úkol vytvořen, Komentář vytvořen" in told,
          "Jira: event's window says its webhook is to set up by hand, with the address and its token and the events "
          "to tick (plan 70)", json.dumps([rows, address[:60], told[-200:]], ensure_ascii=False))
    _jira_events_picked_from_a_panel(b)
    open_step(b, ".editor-canvas .vue-flow__node[data-id=j]")
    loaded(b, "!!document.querySelector('#param-what')")
    visible = ("['key', 'project', 'summary', 'text', 'jql', 'comment_id'].filter(name => "
               "document.querySelector(`.settings-window [data-param=${name}]`)?.offsetParent)")
    creating = b.js(visible)
    b.js("(() => { const s = document.querySelector('#param-what'); s.value = 'comment'; "
         "s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    loaded(b, "!!document.querySelector('.settings-window [data-param=text]')?.offsetParent")
    commenting = b.js(visible)
    b.key("Escape", "Escape", 27)
    check(creating == ["project", "summary"] and commenting == ["key", "text"],
          "the step Jira's window shows only the fields of the operation chosen (plan 70)",
          json.dumps([creating, commenting]))
    errors.fresh(b)


def _jira_events_picked_from_a_panel(b):
    """Plan 73 (the owner, 8. 12.: the list of checkboxes was ugly, make it modern): the events are chips;
    Choose… opens a panel with a search and the events by groups; a group's box ticks all of it; Escape closes the
    panel, not the window, and gives the focus back; a chip's × removes it."""
    picker = "[data-picker=events]"
    chips = f"[...document.querySelectorAll('{picker} [data-chip]')].map(e => e.dataset.chip)"
    open_step(b, ".editor-canvas .vue-flow__node[data-id=e]")
    loaded(b, f"!!document.querySelector('{picker} [data-picker-open]')")
    before = b.js(chips)
    press(b, f"{picker} [data-picker-open]")
    loaded(b, "!!document.activeElement?.matches('[data-picker-search]')")
    _both_themes_and_a_phone(b, "jira-events-picker")
    b.js("(() => { const e = document.querySelector('[data-picker-search]'); e.value = 'sprint'; "
         "e.dispatchEvent(new Event('input', {bubbles: true})); })()")
    loaded(b, f"document.querySelectorAll('{picker} [data-picker-group]').length === 1")
    groups = b.js(f"[...document.querySelectorAll('{picker} [data-picker-group]')].map(e => e.dataset.pickerGroup)")
    press(b, f"{picker} [data-picker-all]")
    loaded(b, f"{chips}.length === {len(before) + 5}")
    b.key("Escape", "Escape", 27)
    loaded(b, f"!document.querySelector('{picker} .picker-panel')")
    kept = b.js("!!document.querySelector('.settings-window') && !!document.activeElement?.matches('[data-picker-open]')")
    # review of plans 69-73: Escape with the focus on Choose… (the panel open) closes the panel, not the window
    press(b, f"{picker} [data-picker-open]")
    loaded(b, f"!!document.querySelector('{picker} .picker-panel')")
    b.js(f"document.querySelector('{picker} [data-picker-open]').focus()")
    b.key("Escape", "Escape", 27)
    loaded(b, f"!document.querySelector('{picker} .picker-panel')")
    kept = kept and b.js("!!document.querySelector('.settings-window')")
    press(b, f"{picker} [data-chip='sprint_deleted'] button")
    loaded(b, f"!{chips}.includes('sprint_deleted')")
    after = b.js(chips)
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('.settings-window')")
    check(before == ["jira:issue_created", "comment_created"] and groups == ["Sprinty"] and kept
          and after == ["jira:issue_created", "comment_created", "sprint_created", "sprint_started", "sprint_closed",
                        "sprint_updated"],
          "Jira's events are chips, picked from a panel with a search and by groups; Escape closes only the panel; a "
          "chip's × removes it (plan 73)", json.dumps([before, groups, kept, after], ensure_ascii=False))


def _a_flow_of_akamai(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.config import load_settings
    from flowyard.credentials import service
    from flowyard.models import User
    from flowyard.secret_box import SecretBox

    owner = db.scalar(select(User).where(User.email == EMAIL))
    credential = service.create(db, owner, SecretBox(load_settings().encryption_key),
                                project_id=_personal_project_of_the_owner(db), name="Akamai walk", type="akamai",
                                production={"host": "akab-walk.luna.akamaiapis.net", "client_token": "akab-ct-walk",
                                            "client_secret": "walk-secret-of-the-client=", "access_token": "akab-at-walk"},
                                uat_uses_production=True)
    made = workflows.create(db, owner, name="Akamai's calls")
    start = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
             "credentials": {}, "settings": {}}
    called = {"id": "a", "name": "Call", "type": "akamai", "type_version": 1, "position": [300, 0],
              "params": {"action": "call", "path": ""}, "credentials": {"edgegrid": credential.id}, "settings": {}}
    bare = {**called, "id": "b", "name": "Bare", "position": [300, 200], "credentials": {}}
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start, called, bare],
        "edges": [{"from": "m", "output": "main", "to": "a", "input": "main"},
                  {"from": "m", "output": "main", "to": "b", "input": "main"}]})
    return made.id


def akamai_s_address_before_its_path(b):
    """Plan 71 (the owner, 8. 12.): an Akamai call's window shows the credential's API address before the path and
    offers common paths; without a credential chosen, no address (Review Focus 3)."""
    flow = _in_the_database(_a_flow_of_akamai)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 3")
    open_step(b, ".editor-canvas .vue-flow__node[data-id=a]")
    loaded(b, "!!document.querySelector('[data-address-before]')")
    # the paths offered in the field's list (plan 64 in place of plan 71's datalist)
    shown = b.js("[document.querySelector('[data-address-before]').textContent.trim(), [...document.querySelectorAll("
                 "'[data-offered=path] [role=option]')].map(e => e.dataset.offeredValue).includes('/papi/v1/groups'), "
                 "document.querySelector('#param-path').getAttribute('role')]")
    _both_themes_and_a_phone(b, "akamai-address")
    b.key("Escape", "Escape", 27)
    loaded(b, "!document.querySelector('[data-address-before]')")
    open_step(b, ".editor-canvas .vue-flow__node[data-id=b]")
    loaded(b, "!!document.querySelector('#param-path')")
    bare = b.js("!!document.querySelector('[data-address-before]')")
    b.key("Escape", "Escape", 27)
    check(shown == ["https://akab-walk.luna.akamaiapis.net", True, "combobox"] and bare is False,
          "an Akamai call shows its credential's address before the path and offers common paths; none without a "
          "credential (plan 71)", json.dumps([shown, bare]))
    errors.fresh(b)


def _a_flow_of_offered_fields(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Offered values")

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params,
                "credentials": {}, "settings": {}}

    nodes = [step("w", "webhookTrigger", "Hook", {"path": "offered-walk", "method": "POST", "auth": "hmac",
                                                    "respond": "respond_step"}, 0),
             step("f", "fromFile", "Read", {"format": "csv"}, 260),
             step("d", "dateTime", "When", {"operation": "format", "pattern": "", "zone": "UTC"}, 520),
             step("r", "respondToWebhook", "Answer", {"code": 200}, 780),
             step("s", "scheduleTrigger", "Every morning", {"mode": "at", "at": "08:00"}, 0, 220)]
    edges = [{"from": one, "output": "main", "to": two, "input": "main"}
             for one, two in (("w", "f"), ("f", "d"), ("d", "r"), ("s", "f"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def _newest_params(flow):
    def read(db):
        from sqlalchemy import select

        from flowyard.models import WorkflowVersion

        newest = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == flow)
                           .order_by(WorkflowVersion.number.desc()).limit(1))
        return {node["id"]: node["params"] for node in newest.definition["nodes"]}
    return _in_the_database(read)


def _retype(b, selector, text):
    """Select a field's text and type over it as a person does (real input: its change comes when it is left)."""
    b.js(f"document.querySelector({json.dumps(selector)}).focus(); document.querySelector({json.dumps(selector)}).select()")
    b.type_text(text)


def _escape_window(b):
    """Close the step's window by Escape: a field's list open closes first (plan 64), so up to three times."""
    for _attempt in range(3):
        b.key("Escape", "Escape", 27)
        if until(b, "!document.querySelector('.settings-window')", timeout=2):
            return
    loaded(b, "!document.querySelector('.settings-window')")


def fields_offer_values(b):
    """Plan 64 (the owner, 8. 12.): a field offers values in a list under it and takes anything typed: the CSV's
    separator by name (Tab), the time zone narrowed by typing, an expression kept, the date pattern's sample, Respond
    to webhook's codes with their names, the Webhook's Fill in for (one Undo), Schedule's time picker."""
    flow = _in_the_database(_a_flow_of_offered_fields)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 5")
    options = "(name) => [...document.querySelectorAll(`[data-offered=${name}] [role=option]`)]"
    # the separator: a tab picked from the list, shown by its name
    open_step(b, ".editor-canvas .vue-flow__node[data-id=f]")
    loaded(b, "!!document.querySelector('#param-delimiter')")
    b.js("document.querySelector('#param-delimiter').focus()")
    loaded(b, "document.querySelector('#param-delimiter').getAttribute('aria-expanded') === 'true'")
    b.js(f"({options})('delimiter').find((e) => e.dataset.offeredValue === '\\t').click()")
    loaded(b, "document.querySelector('#param-delimiter').value === 'Tabulátor'")  # the walk-through is in Czech
    closed_after_pick = b.js("document.querySelector('#param-delimiter').getAttribute('aria-expanded') === 'false'")
    _escape_window(b)
    loaded(b, "!document.querySelector('.settings-window')")
    # the time zone narrowed by typing, picked by the arrow and Enter; Escape with the list open keeps the window
    open_step(b, ".editor-canvas .vue-flow__node[data-id=d]")
    loaded(b, "!!document.querySelector('#param-zone')")
    _retype(b, "#param-zone", "prag")
    loaded(b, f"({options})('zone').filter((e) => e.offsetParent).map((e) => e.dataset.offeredValue).join() === 'Europe/Prague'")
    _both_themes_and_a_phone(b, "offered-values")
    b.key("ArrowDown", "ArrowDown", 40)
    b.key("Enter", "Enter", 13)
    loaded(b, "document.querySelector('#param-zone').value === 'Europe/Prague'")
    picked = b.js("document.querySelector('#param-zone').value")
    _retype(b, "#param-zone", "{{ json.zone }}")
    b.key("Enter", "Enter", 13)  # no option moved to: what was typed stays (review focus 1)
    kept = b.js("document.querySelector('#param-zone').value")
    b.js("document.querySelector('#param-zone').focus()")
    b.key("ArrowDown", "ArrowDown", 40)  # nothing matched the expression: the arrow opens the whole list
    loaded(b, "document.querySelector('#param-zone').getAttribute('aria-expanded') === 'true'")
    b.key("Escape", "Escape", 27)  # the list closes, the window stays (review focus 2)
    loaded(b, "document.querySelector('#param-zone').getAttribute('aria-expanded') === 'false'")
    window_kept = b.js("!!document.querySelector('.settings-window')")
    _retype(b, "#param-pattern", "DD.MM.YYYY")
    b.key("Tab", "Tab", 9)
    loaded(b, "!!document.querySelector('[data-pattern-sample]')")
    sample = b.js("document.querySelector('[data-pattern-sample]').textContent.trim()")
    _escape_window(b)
    # Respond to webhook's code: 404 picked by its name; letters refused in words
    open_step(b, ".editor-canvas .vue-flow__node[data-id=r]")
    loaded(b, "!!document.querySelector('#param-code')")
    b.js("document.querySelector('#param-code').focus()")
    b.js(f"({options})('code').find((e) => e.dataset.offeredValue === '404').click()")
    loaded(b, "document.querySelector('#param-code').value === '404'")
    _retype(b, "#param-code", "abc")
    b.key("Tab", "Tab", 9)
    loaded(b, "!!document.querySelector('[data-param=code] .settings-problem')")
    _escape_window(b)
    # nothing is saved past it (review of plan 96): the window opens at what was typed
    press(b, "[data-save-menu]")
    loaded(b, "!!document.querySelector('[data-save=uat]')")
    press(b, "[data-save=uat]")
    stopped = until(b, "document.querySelector('#param-code')?.value === 'abc' && !document.querySelector('[data-save-dialog][open]')")
    _retype(b, "#param-code", "404")
    b.key("Tab", "Tab", 9)
    loaded(b, "!document.querySelector('[data-param=code] .settings-problem')")
    _escape_window(b)
    # the Webhook's Fill in for: GitHub's four fields at once, one Undo takes them back
    open_step(b, ".editor-canvas .vue-flow__node[data-id=w]")
    loaded(b, "!!document.querySelector('[data-fill-in=GitHub]')")
    press(b, "[data-fill-in=GitHub]")  # buttons: arrows never fill in (review of plans 64-67)
    loaded(b, "document.querySelector('#param-signature_prefix').value === 'sha256='")
    filled = [b.js("document.querySelector('#param-signature_header').value"), ""]
    _escape_window(b)
    b.key("z", "KeyZ", 90, modifiers=2)
    open_step(b, ".editor-canvas .vue-flow__node[data-id=w]")
    loaded(b, "!!document.querySelector('#param-signature_prefix')")
    undone = b.js("document.querySelector('#param-signature_prefix').value")
    _escape_window(b)
    # Schedule's time: the browser's time picker
    open_step(b, ".editor-canvas .vue-flow__node[data-id=s]")
    loaded(b, "!!document.querySelector('#param-at')")
    picker = b.js("document.querySelector('#param-at').type")
    _escape_window(b)
    save_to(b, "uat")
    loaded(b, f"{STATUS}.includes('3')")  # saved to UAT as version 3 (1: made, 2: the flow above)
    saved = _newest_params(flow)
    check(closed_after_pick and picked == "Europe/Prague" and kept == "{{ json.zone }}" and window_kept
          and sample.startswith("Teď: ")
          and filled == ["X-Hub-Signature-256", ""] and undone == "" and picker == "time"
          and saved["f"]["delimiter"] == "\t" and saved["d"]["zone"] == "{{ json.zone }}"
          and saved["d"]["pattern"] == "DD.MM.YYYY" and stopped and saved["r"]["code"] == 404
          and not saved["w"].get("signature_prefix"),
          "a field offers values in a list and takes anything typed: Tab by its name, a zone narrowed and picked by the "
          "keyboard, an expression kept, Escape closes only the list, the pattern's sample, a code picked by its name and "
          "letters refused and not saved, Fill in for GitHub undone at once, a time picker (plan 64)",
          json.dumps([picked, kept, window_kept, sample, filled, undone, picker,
                      {key: saved[key] for key in ("f", "d", "r")}, saved["w"].get("signature_prefix")],
                     ensure_ascii=False))
    errors.fresh(b)


def _a_flow_with_fields(db):
    from sqlalchemy import select

    from flowyard import workflow_versions, workflows
    from flowyard.models import User

    owner = db.scalar(select(User).where(User.email == EMAIL))
    made = workflows.create(db, owner, name="Fields of the input")

    def step(node_id, kind, name, params, x, y=0):
        return {"id": node_id, "name": name, "type": kind, "type_version": 1, "position": [x, y], "params": params,
                "credentials": {}, "settings": {}}

    data = [{"name": "customer.email", "value": "a@example.com"}, {"name": "total", "value": "{{ 5 }}"},
            {"name": "tags", "value": "{{ ['a', 'b'] }}"}]
    nodes = [step("m", "manualTrigger", "Start", {}, 0), step("s", "set", "Data", {"fields": data}, 260),
             step("o", "sort", "Sort", {"field1": "total"}, 520, -200), step("p", "splitOut", "Split", {"field": "tags"},
                                                                               520, 0),
             step("r", "removeDuplicates", "Once", {"compare": "fields", "fields": ""}, 520, 200),
             step("x", "set", "Copy", {"fields": [{"name": "copy", "value": ""}]}, 520, 400),
             step("z", "sort", "Not run", {"field1": ""}, 800, 400)]
    edges = [{"from": one, "output": "main", "to": two, "input": "main"}
             for one, two in (("m", "s"), ("s", "o"), ("s", "p"), ("s", "r"), ("s", "x"))]
    workflow_versions.save(db, owner, made.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": nodes, "edges": edges})
    return made.id


def fields_of_the_input_offered(b):
    """Plan 65 (the owner, 8. 12.): a field that names a field of the input offers the names the input has (a list's
    fields for Split out), several names one after another, a field dragged from the Input panel writes its plain name
    (an expression into a plain field, as before), a step not run offers nothing."""
    flow = _in_the_database(_a_flow_with_fields)
    b.viewport(WIDE, HEIGHT)
    b.goto(base + f"/workflows/{flow}/editor")
    loaded(b, f"{STEPS} === 7")
    press(b, "[data-run-button]")
    until(b, f"{STATUS}.includes('hotový') || {STATUS}.includes('selhal')", timeout=30)
    offered = "(name) => [...document.querySelectorAll(`[data-offered=${name}] [role=option]`)].map((e) => e.dataset.offeredValue)"
    # Sort: the fields' names, never through the list
    open_step(b, ".editor-canvas .vue-flow__node[data-id=o]")
    sort_field = "#row-order-0-field"  # Sort's field: a cell of its rows (plan 66)
    # the field is one that offers from the start; the names come with the input's items
    loaded(b, "!!document.querySelector('[data-rows=order] [role=option]')")
    sort_names = b.js("[...document.querySelectorAll('[data-rows=order] [role=option]')].map((e) => e.dataset.offeredValue)")
    press(b, ".settings-window [data-items-view=schema]")  # the fields to drag are the schema's
    # a field dragged from the Input panel: its plain name
    loaded(b, "!!document.querySelector('.settings-window [data-field-path=\"customer.email\"]')")
    b.js("document.querySelector('.settings-window [data-field-path=\"customer.email\"]').scrollIntoView({block: 'center'})")
    b.drag_and_drop(b.centre('.settings-window [data-field-path="customer.email"]'), b.centre(sort_field))
    until(b, f"document.querySelector('{sort_field}').value === 'customer.email'", timeout=5)
    dropped = b.js(f"document.querySelector('{sort_field}').value")
    _escape_window(b)
    # Split out: only the fields that hold a list
    open_step(b, ".editor-canvas .vue-flow__node[data-id=p]")
    loaded(b, "!!document.querySelector('[data-offered=field] [role=option]')")
    split_names = b.js(f"({offered})('field')")
    _escape_window(b)
    # Remove duplicates: two names, one after another; one chosen is not offered again
    open_step(b, ".editor-canvas .vue-flow__node[data-id=r]")
    loaded(b, "!!document.querySelector('[data-offered=fields] [role=option]')")
    b.js("document.querySelector('#param-fields').focus()")
    b.js("[...document.querySelectorAll('[data-offered=fields] [role=option]')].find((e) => e.dataset.offeredValue === 'total').click()")
    loaded(b, "document.querySelector('#param-fields').value === 'total'")
    b.js("document.querySelector('#param-fields').blur(); document.querySelector('#param-fields').focus()")
    loaded(b, "document.querySelector('#param-fields').getAttribute('aria-expanded') === 'true'")
    again = b.js(f"({offered})('fields').filter((one) => [...document.querySelectorAll('[data-offered=fields] "
                 "[role=option]')].length)")
    _both_themes_and_a_phone(b, "input-fields")
    b.js("[...document.querySelectorAll('[data-offered=fields] [role=option]')].find((e) => e.dataset.offeredValue === 'customer.email').click()")
    loaded(b, "document.querySelector('#param-fields').value === 'total, customer.email'")
    several = b.js("document.querySelector('#param-fields').value")
    _escape_window(b)
    # a plain text field (Set's value): the expression, as before
    open_step(b, ".editor-canvas .vue-flow__node[data-id=x]")
    loaded(b, "!!document.querySelector('.settings-window [data-items-view=schema]')")
    if not b.js("!!document.querySelector('.settings-window [data-field-path=total]')"):
        press(b, ".settings-window [data-items-view=schema]")
    loaded(b, "!!document.querySelector('.settings-window [data-field-path=total]')")
    value = "[data-param=fields] .expr-field input"
    b.drag_and_drop(b.centre(".settings-window [data-field-path=total]"), b.centre(value))
    until(b, f"document.querySelector('{value}').value.includes('total')", timeout=5)
    plain = b.js(f"document.querySelector('{value}').value")
    _escape_window(b)
    # a step not run: nothing to offer
    open_step(b, ".editor-canvas .vue-flow__node[data-id=z]")
    loaded(b, "!!document.querySelector('[data-rows=order] input[data-cell=field]')")
    not_run = b.js("document.querySelectorAll('[data-rows=order] [role=option]').length")
    _escape_window(b)
    check({"customer.email", "total", "tags"} <= set(sort_names) and not any("[" in one or one.startswith("tags.")
                                                                             for one in sort_names)
          and dropped == "customer.email" and split_names == ["tags"] and "total" not in again
          and several == "total, customer.email" and "{{" in plain and not_run == 0,
          "a field of the input offers the names the input has (a list's for Split out), several one after another, a "
          "field dragged in writes its plain name (an expression into a plain field), a step not run offers nothing "
          "(plan 65)", json.dumps([sort_names, dropped, split_names, again, several, plain, not_run]))
    errors.fresh(b)


def _a_flow_with_two_mailboxes(db, port):
    """Email received with a mailbox on the walk-through's fake IMAP server, and a second credential with the wrong
    password; the fake server is an internal host the administrator allowed."""
    from sqlalchemy import select

    from flowyard import instance_settings, workflow_versions, workflows
    from flowyard.credentials import service
    from flowyard.models import User
    from tests.fakes import imap

    owner = db.scalar(select(User).where(User.email == EMAIL))
    allowed = instance_settings.http_allowed_hosts(db)
    if "127.0.0.1" not in allowed:
        instance_settings.set(db, "runs.http_allowed_hosts", "\n".join([*allowed, "127.0.0.1"]))
    home = _personal_project_of_the_owner(db)
    made = [service.create(db, owner, _secret_box(), project_id=home, name=name, type="imap", uat_uses_production=True,
                           production={"host": "127.0.0.1", "port": str(port), "security": "none", "user": imap.USER,
                                       "password": password}).id
            for name, password in (("Folders right", imap.PASSWORD), ("Folders wrong", "not-the-password-1"))]
    flow = workflows.create(db, owner, name="Mail by folder")
    start = {"id": "e", "name": "Mail", "type": "emailTrigger", "type_version": 1, "position": [0, 0],
             "params": {"folder": "INBOX"}, "credentials": {"mailbox": made[0]}, "settings": {}}
    workflow_versions.save(db, owner, flow.id, target="uat", base_version=1, definition={
        "engine_version": 1, "settings": {}, "nodes": [start], "edges": []})
    return flow.id, made


def choices_loaded_from_the_service(b):
    """Plan 67 (the owner, 8. 12.): Load from the service fills a field's list with the service's own (the mailbox's
    folders); one is picked; another credential drops the list, and its refusal is said under the field."""
    from tests.fakes import imap

    box = imap.Mailbox()
    server, port = imap.start(box)
    try:
        flow, (right, wrong) = _in_the_database(lambda db: _a_flow_with_two_mailboxes(db, port))
        b.viewport(WIDE, HEIGHT)
        b.goto(base + f"/workflows/{flow}/editor")
        loaded(b, f"{STEPS} === 1")
        open_step(b, ".editor-canvas .vue-flow__node[data-id=e]")
        loaded(b, "!!document.querySelector('[data-load=folder] button:not([disabled])')")
        press(b, "[data-load=folder] button")
        loaded(b, "!!document.querySelector('[data-load=folder] [data-loaded]')")
        loaded(b, "document.querySelector('#param-folder')?.getAttribute('role') === 'combobox'")
        b.js("document.querySelector('#param-folder').focus()")
        folders = b.js("[...document.querySelectorAll('[data-offered=folder] [role=option]')].map((e) => e.dataset.offeredValue)")
        _both_themes_and_a_phone(b, "loaded-folders")
        b.js("[...document.querySelectorAll('[data-offered=folder] [role=option]')].find((e) => e.dataset.offeredValue === 'Done').click()")
        loaded(b, "document.querySelector('#param-folder').value === 'Done'")
        # another credential: the list loaded with the first is gone; its refusal said under the field
        b.js(f"(() => {{ const s = document.querySelector('#credential-mailbox'); s.value = '{wrong}';"
             " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        loaded(b, "!document.querySelector('[data-load=folder] [data-loaded]')")
        gone = b.js("![...document.querySelectorAll('[data-offered=folder] [role=option]')].some((e) => e.dataset.offeredValue === 'Done')")
        press(b, "[data-load=folder] button")
        loaded(b, "!!document.querySelector('[data-load-problem]')")
        refused = b.js("document.querySelector('[data-load-problem]').textContent.trim()")
        b.js(f"(() => {{ const s = document.querySelector('#credential-mailbox'); s.value = '{right}';"
             " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        loaded(b, "!document.querySelector('[data-load-problem]')")  # the other credential's failure is not this one's
        _escape_window(b)
        check({"INBOX", "Done"} <= set(folders) and gone and refused and "not-the-password-1" not in refused,
              "Load from the service lists the mailbox's folders, one is picked; another credential drops the list "
              "and its refusal is said under the field, without the password (plan 67)",
              json.dumps([folders, gone, refused], ensure_ascii=False))
        errors.fresh(b)
    finally:
        server.shutdown()
        server.server_close()


LDAP_FORM = "form[action='/settings/sign-in/ldap']"
DEMO_OPS = "cn=ops,ou=groups,dc=demo,dc=flowyard"


def _fresh_browser():
    """A browser of its own (no cookies), as another person on another computer."""
    other = Browser(1280, 860)
    browsers.append(other)
    other.viewport(WIDE, HEIGHT)
    return other


def _sees_the_team(other) -> bool:
    other.goto(base + "/")
    loaded(other, "!!document.querySelector('main')")
    return TEAM in text(other)


def ldap_and_sso_from_the_settings(b):
    """Plan 05, Task 7 (design of sign-in through LDAP and OpenID Connect, S1-S8, S16, S17): the
    owner sets up the demo directory and a provider in Settings → Sign-in; a person of the directory
    signs in through the form and a person of the provider through its button, both in another
    browser, and the mapped group gives them the team project; with local sign-in off the page offers
    no local account, and /login?local=1 lets the owner in."""
    import fake_idp_server
    from cdp import free_port

    theme = b.js("document.documentElement.dataset.theme")
    b.viewport(WIDE, HEIGHT)
    b.goto(base + "/settings?section=sign-in")
    loaded(b, "!!document.getElementById('ldap')")
    fill(b, f"{LDAP_FORM} input[name=base_dn]", "dc=demo,dc=flowyard")
    fill(b, f"{LDAP_FORM} textarea[name=mappings]", f"{DEMO_OPS} → {GROUP}")
    submitted(b, f"{LDAP_FORM} button[type=submit]", TOAST_ANNOUNCED)
    submitted(b, "form[action='/settings/sign-in/ldap/enabled'] button", TOAST_ANNOUNCED)
    fill(b, "form[action='/settings/sign-in/ldap/test'] input[name=username]", "lena")
    submitted(b, "form[action='/settings/sign-in/ldap/test'] button", "!!document.querySelector('.test-report')")
    report = b.js("document.querySelector('.test-report').innerText")
    check("uid=lena,ou=people,dc=demo,dc=flowyard" in report and DEMO_OPS in report,
          "Test connection finds a person of the directory and lists their groups", report)
    port = free_port()
    idp, server = fake_idp_server.start(port, {"subject": "nora-1", "email": "nora@example.com", "name": "Nora Sso",
                                              "groups": ["ops"]})
    try:
        b.goto(base + "/settings?section=sign-in")
        press(b, "[data-dialog='new-provider']")
        loaded(b, "document.getElementById('new-provider').open")
        # the internal address shows once its box is ticked (the owner, 3. 12.)
        internal = "!!document.querySelector('#new-provider [name=internal_url]').offsetParent"
        shown = [b.js(internal)]
        b.js("document.querySelector('#new-provider [name=use_internal]').click()")
        shown.append(until(b, internal, timeout=2))
        b.js("document.querySelector('#new-provider [name=use_internal]').click()")
        shown.append(until(b, "!" + internal, timeout=2))
        check(shown == [False, True, True], "a provider's internal address shows only with its box ticked (the owner, 3. 12.)",
              json.dumps(shown))
        for name, value in (("name", "Walk SSO"), ("issuer", f"http://127.0.0.1:{port}"), ("client_id", "flowyard"),
                            ("client_secret", "client-secret-1"), ("allowed_domains", "example.com"),
                            ("mappings", f"ops → {GROUP}")):
            fill(b, f"#new-provider [name={name}]", value)
        # Test the connection (plan 68; the owner, 8. 12.): it saves a provider that works and opens its dialog with
        # the redirect address and the results
        press(b, "#new-provider [data-provider-test]")
        loaded(b, "!!document.querySelector('.provider-test [data-test-result=client]')")
        provider = b.js("document.querySelector('.provider-test').closest('dialog').id.split('-')[1]")
        callback = b.js(f"document.querySelector('#provider-{provider}-edit input[readonly]').value")
        results = b.js("Object.fromEntries([...document.querySelectorAll('.provider-test [data-test-result]')]"
                       ".map(e => [e.dataset.testResult, e.dataset.ok]))")
        shown = b.js(f"document.getElementById('provider-{provider}-edit').matches('[open], .is-open')")
        check(callback == f"{base}/auth/oidc/{provider}/callback" and shown
              and results == {"discovery": "true", "issuer": "true", "keys": "true", "client": "true"},
              "Test the connection saves a new provider that works and opens its dialog with the redirect address and "
              "the results (plan 68)", json.dumps([callback, shown, results]))
        _both_themes_and_a_phone(b, "sso-test")
        b.goto(base + "/settings?section=sign-in")
        submitted(b, f"#provider-{provider} form button", TOAST_ANNOUNCED)
        for width in (WIDE, PHONE):
            b.viewport(width, HEIGHT)
            look(b, "Settings → Sign-in with LDAP and a provider", "settings-sign-in", theme, width)
        b.viewport(WIDE, HEIGHT)
        lena = _fresh_browser()
        lena.goto(base + "/login")
        # One sign-in form (plan 15): with a provider on, the name first; no choice, no buttons.
        loaded(lena, "!!document.querySelector('input[name=step][value=name]')")
        plain = lena.js("!document.querySelector('input[name=source], .sign-in-providers, input[name=password]')")
        for width in (WIDE, PHONE):
            lena.viewport(width, HEIGHT)
            look(lena, "the sign-in page with a directory and a provider", "sign-in-ways", "dark", width)
        lena.viewport(WIDE, HEIGHT)
        fill(lena, "input[name=email]", "lena")
        press(lena, "form[action='/login'] button[type=submit]")
        loaded(lena, "!!document.querySelector('input[name=password]')")
        look(lena, "the password step of signing in", "sign-in-password", "dark", WIDE)
        fill(lena, "input[name=password]", "lena-demo-password")
        press(lena, "form[action='/login'] button[type=submit]")
        loaded(lena, "location.pathname === '/'")
        check(plain and _sees_the_team(lena), "a person of the directory signs in by the name first, then the password, "
              "and the mapped group gives them the team project", text(lena)[:300])
        nora = _fresh_browser()
        nora.goto(base + "/login")
        loaded(nora, "!!document.querySelector('input[name=step][value=name]')")
        fill(nora, "input[name=email]", "nora@example.com")
        press(nora, "form[action='/login'] button[type=submit]")
        loaded(nora, "location.pathname === '/'")
        check(_sees_the_team(nora) and "Nora Sso" in text(nora),
              "an address of the provider's domain goes to the provider and back signed in, and the mapped group gives "
              "them the team project", text(nora)[:300])
    finally:
        server.shutdown()
    b.goto(base + "/settings?section=sign-in")
    press(b, "[data-dialog='local-off']")
    loaded(b, "document.getElementById('local-off').open")
    submitted(b, "#local-off form[action='/settings/sign-in/local'] button[type=submit]", TOAST_ANNOUNCED)
    owner = _fresh_browser()
    owner.goto(base + "/login")
    loaded(owner, "!!document.querySelector('main')")
    # Local sign-in off: the owner's own password at /login is the one sentence (review of plan 15, M3).
    sign_in(owner, EMAIL, PASSWORD, page="!!document.querySelector('.problems, [role=alert]')")
    offered = owner.js("location.pathname !== '/login' || !!document.querySelector('.account-name')")
    owner.goto(base + "/login?local=1")
    loaded(owner, "!!document.querySelector('input[name=local][value=\"1\"]')")
    fill(owner, "input[name=email]", EMAIL)
    fill(owner, "input[name=password]", PASSWORD)
    press(owner, "form[action='/login'] button[type=submit]")
    loaded(owner, "location.pathname === '/'")
    check(not offered and owner.js("!!document.querySelector('.account-name')"),
          "with local sign-in off /login refuses the owner's password, and /login?local=1 lets the owner in",
          str(offered))
    b.goto(base + "/settings?section=sign-in")
    submitted(b, "form[action='/settings/sign-in/local'] button", TOAST_ANNOUNCED)
    errors.fresh(b)


def log_and_updates(b):
    """Settings → Log and Settings → Updates in both themes."""
    theme = b.js("document.documentElement.dataset.theme")
    for step in range(2):
        if step:
            b.viewport(WIDE, HEIGHT)
            b.goto(base + "/settings?section=log")
            press(b, THEME_SWITCH)
            theme = "light" if theme == "dark" else "dark"
            loaded(b, f"document.documentElement.dataset.theme === '{theme}'")
        the_log(b, theme)
        the_updates(b, theme)
    errors.fresh(b)


def report():
    for label, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + label + (f": {detail}" if detail else ""))
    for part in left_out:
        print("LEFT OUT " + part)
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)


def nothing_unexpected():
    """What the browsers said on their consoles all the way."""
    console = [e for browser in browsers for e in browser.console_errors]
    exceptions = [e for browser in browsers for e in browser.exceptions]
    for browser in browsers:
        errors.fresh(browser)
    csp = [e for e in errors.all if e.startswith("CSP")] + [e for e in console if e.startswith("[security]")]
    check(not csp, "no CSP violations in any step", json.dumps(csp))
    unexpected = [e for e in console if not expected(e)]
    check(exceptions == [] and unexpected == [], "no JS exceptions or unexpected console errors in any step",
          json.dumps(exceptions + unexpected))


b = Browser(1280, 860)
browsers = [b]
ONLY = os.environ.get("WALK_ONLY")  # names of steps, separated by commas: only those, after the first sign-in
try:
    choose_the_database(b)
    foundation(b)
    if ONLY:
        for name in ONLY.split(","):
            try:
                globals()[name](b)
            except Exception as error:  # the other parts still tell how they are
                check(False, f"{name} went on to its end", f"{type(error).__name__}: {error}")
        nothing_unexpected()
        report()
    for width in (WIDE, PHONE):
        every_page(b, "dark", width)
    switch_to_light(b)
    switch_after_a_refused_form(b)
    links_move_the_focus(b)
    for width in (WIDE, PHONE):
        every_page(b, "light", width)
    toast_with_js(b, "light")
    the_toast_leaves_the_focus_free(b)
    keeps_the_place_after_saving(b, "light")
    without_javascript(b)
    users_groups_and_keys(b, *overview_and_projects(b))
    log_and_updates(b)
    admins_keys_and_trash(b)
    permissions_on_workflows(b)
    the_editor(b)
    the_connection_toolbar(b)
    runs_of_a_workflow(b)
    a_runner_runs_to_a_step(b)
    the_editor_loses_nothing(b)
    the_editor_that_could_not_load(b)
    the_editor_over_plain_http(b)
    credentials_in_a_run(b)
    an_oauth2_credential_is_connected(b)
    services_in_a_run(b)
    a_mailbox_starts_a_workflow(b)
    the_days_of_a_schedule_are_ticked(b)
    a_schedule_is_built_by_clicking_a_cron(b)
    jira_steps_in_the_editor(b)
    akamai_s_address_before_its_path(b)
    fields_offer_values(b)
    fields_of_the_input_offered(b)
    choices_loaded_from_the_service(b)
    steps_are_copied_and_pasted(b)
    versions_in_the_editor(b)
    tasks_and_backups(b)
    a_value_is_built_by_clicking(b)
    a_value_is_joined_from_several(b)
    a_condition_is_built_by_clicking(b)
    conditions_in_groups_and_how_many_items(b)
    a_value_goes_into_every_field_of_every_step(b)
    runs_that_go_on(b)
    notifications_in_settings(b)
    the_fields_of_an_ai_s_data(b)
    a_step_turned_off_from_its_bar(b)
    web_forms(b)
    the_mail_server_of_the_instance(b)
    a_forgotten_password(b)
    credentials_in_a_vault(b)
    an_approval(b)
    project_variables_and_chat_starts(b)
    akamai_and_code(b)
    step_packages(b)
    packages_on_a_phone(b)
    a_package_chosen_with_steps_outside_it(b)
    back_and_forward_in_a_step_s_window(b)
    a_draft_comes_back_and_a_save_is_named(b)
    a_save_without_somebody_s_credential(b)
    the_night_of_5_december(b)
    only_the_code_step_is_javascript(b)
    a_bot_s_token_says_where_its_chat_goes(b)
    the_scroll_bars_are_flowyard_s(b)
    a_form_comes_from_n8n(b)
    more_steps_come_from_n8n(b)
    each_item_from_n8n_reads_its_own(b)
    a_field_of_an_earlier_step_goes_in_as_it_can_be_read(b)
    a_file_of_a_form_is_seen_and_sent_on(b)
    files_of_runs_are_cleaned(b)
    typed_then_pressed(b)
    database_move_and_the_form_step(b)
    the_side_panel_folds(b)
    pins_typed_and_kept(b)
    unfinished_steps_marked(b)
    a_workflow_exported_and_imported(b)
    a_custom_step_installed_and_run(b)
    a_custom_step_made_tried_and_installed(b)
    a_custom_step_led_through_its_stages(b)
    the_guide_and_a_pasted_step(b)
    pages_open_at_once(b)
    switch_with_its_cases(b)
    debugging_step_by_step(b)
    a_step_runs_from_its_window(b)
    a_call_beside_pinned_data(b)
    run_environments_and_webhook_tokens(b)
    ldap_and_sso_from_the_settings(b)
except Exception as error:  # a step that cannot go on: what was checked so far is still printed
    check(False, "the walk-through went on to the end", f"{type(error).__name__}: {error}")
else:
    nothing_unexpected()
finally:
    for browser in browsers:
        browser.close()

report()
