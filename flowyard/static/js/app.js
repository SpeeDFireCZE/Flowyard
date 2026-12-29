// SPDX-License-Identifier: AGPL-3.0-or-later
// The little the server pages do with JavaScript (loaded with defer, no dependencies). Every
// page works without it: a toast then stays in the page above the heading (noscript.css).
//  - Toasts ([data-toast]): app.css floats them at the top of the window. The words go into
//    the empty live region after the toast ([data-toast-announce]), so a screen reader
//    announces them. The cross ([data-toast-close]) appears and closes the toast, and the focus
//    goes on from the content (<main id="content">). A success or info toast goes by itself
//    after 6 s (not while the pointer or the focus is on it); an error and a warning, which asks
//    for something, stay until they are closed. The focus landing under a toast takes one that
//    goes away and brings the focused element into view below one that stays (WCAG 2.4.11);
//    <html data-js> tells app.css that app.js runs (else a toast fades by itself).
//  - ?saved= leaves the address once its toast is shown, so a reload does not show it again.
//  - After a save the page stays where it was: a POST form of a signed-in page (body.shell)
//    remembers the position on submit, and the next load of the same path (the query left out)
//    within 10 s goes back there before its first frame. Any next load forgets it, so a refused
//    form, answered at its own address, starts at the top with its summary. A second click on its
//    button while the answer is on its way sends nothing.
//  - Dialogs (<dialog>, templates/_macros.html): a button [data-dialog=<id>] opens its dialog with
//    showModal(), so the browser makes the rest of the page inert and Escape closes it; the
//    address (#<id>) opens a dialog of the class reveal too, on load and on hashchange, and so
//    does a refused form that drew one open (is-open). A row's button carries what its dialog
//    needs: the form's address (data-dialog-action), the name in its title (data-dialog-name)
//    and the project to choose (data-dialog-value). The focus goes to the first field with a
//    problem, else the first field, else Cancel; when the dialog closes it comes back to the
//    button (to the menu's button, [data-menu-button], when it came from a row's menu). Cancel
//    ([data-dialog-close]) is a link to #content, which without JavaScript hides the card. A page
//    that comes back with its dialog open (after a change of the members, say) has its toast, and
//    the problems of a refused form, in the dialog under the heading: behind the backdrop they
//    would be dimmed, out of reach and, the rest of the page being inert, unheard. There a toast
//    stays until it is closed or the dialog closes.
//  - The menu of a row (templates/_macros.html row_menu_light): the page draws only the row's
//    actions ([data-menu-from]); the button ([data-menu-button]) and the menu (role menu) are made
//    from them here, first thing. The button opens the menu with the focus on its first item; the
//    arrow keys, Home and End move between the items, Escape closes it and gives the focus back to
//    the button, Tab closes it and goes on from the button, and a click elsewhere closes it. One
//    menu is open at a time. A dialog the address opens for a row (an item of its menu that is a
//    link to the page with the dialog, data-dialog-return) shows the row behind it and gives the
//    focus back to the row's menu button.
//  - A key shown once (templates/_api_keys.html): Copy ([data-copy=<id of the field>]) puts it on
//    the clipboard (navigator.clipboard, which only a secure page has; else the field is selected
//    for Ctrl+C) and says so in [data-copy-status]. ?key= leaves the address like ?saved=, and
//    when the page is left the key (.secret-card) leaves the page, so the way back (the browser's
//    cache of pages) does not show it again. The card is whole in the window when the page comes,
//    also when the place kept after the save would leave it under the fold, and the focus is on
//    its heading (tabindex -1), which a screen reader reads with the warning that the key is
//    shown only now.
//  - The colour of a project (templates/_macros.html color_field): next to the browser's picker
//    ([data-color-preview=<id of the picker>]) the project's tile in the colours this theme draws
//    the chosen colour in, and its code. The server derives them (/project-colors.css?c=<rrggbb>,
//    the rules of the saved colours), so a new choice asks for its little style sheet and the
//    preview changes once it has come; a quick run of choices while dragging asks only for the
//    last one. Without JavaScript the preview stays hidden and the picker shows the colour.
//  - a list with a filter above it (filterList: the projects and workflows of a key);
//  - A toast that comes while the page is open, from a <template> of the page (showToast): how a run ended; overview.js
//    and tasks.js show theirs with window.flowyard.showToast. All stand at the same place, so the new one is over the
//    others: one that would go by itself goes at once, an error waits under it.
// Adapted from Jellyscope (same author).
(function () {
  "use strict";

  var STAYS_FOR = 6000; // ms a success toast stays
  var LEAVES_IN = 200; // ms of the fade in app.css (.toast.is-leaving), then it is removed
  var ANNOUNCE_AFTER = 150; // ms: the screen reader has seen the empty region before it is filled
  var PLACE_KEY = "flowyard:place"; // sessionStorage: this tab only, gone when it closes
  var PLACE_HOLDS = 10000; // ms: a later visit of the same page must not jump down by itself
  var SENT_HOLDS = 8000; // ms a form that is on its way is not sent again: a double click made two workflows, two keys
  var sent = new WeakMap(); // form -> when it went and by which of its buttons

  // The element of `selector` an event came from, null for none (the document itself has no closest).
  function cameFrom(event, selector) {
    return event.target.closest ? event.target.closest(selector) : null;
  }

  function stays(toast) {
    return ["error", "warning"].indexOf(toast.getAttribute("data-level")) >= 0;
  }

  function dismiss(toast, region) {
    if (toast.classList.contains("is-leaving")) {
      return;
    }
    toast.classList.add("is-leaving");
    window.setTimeout(function () {
      toast.remove();
      if (region) {
        region.remove();
      }
    }, LEAVES_IN);
  }

  // The region speaks for the toast: the toast is no second live region, and its words are not
  // read twice while browsing.
  function announce(toast) {
    var region = toast.nextElementSibling;
    var words = toast.querySelector(".toast-text");
    if (!region || !region.hasAttribute("data-toast-announce") || !words) {
      return null;
    }
    toast.removeAttribute("role");
    words.setAttribute("aria-hidden", "true");
    window.setTimeout(function () {
      region.textContent = words.textContent;
    }, ANNOUNCE_AFTER);
    return region;
  }

  function setUpToast(toast) {
    var region = announce(toast);
    var close = toast.querySelector("[data-toast-close]");
    if (close) {
      close.hidden = false;
      close.addEventListener("click", function () {
        dismiss(toast, region);
        var dialog = toast.closest("dialog[open]");
        var content = document.getElementById("content");
        if (dialog) {
          focusInDialog(dialog);
        } else if (content) {
          content.focus({ preventScroll: true });
        }
      });
    }
    if (stays(toast)) {
      return;
    }
    var timer = null;
    function start() {
      window.clearTimeout(timer);
      timer = window.setTimeout(function () {
        if (!toast.closest("dialog[open]")) {
          dismiss(toast, region);
        }
      }, STAYS_FOR);
    }
    function pause() {
      window.clearTimeout(timer);
    }
    toast.addEventListener("mouseenter", pause);
    toast.addEventListener("mouseleave", start);
    toast.addEventListener("focusin", pause);
    toast.addEventListener("focusout", start);
    start();
  }

  function showToast(template, words) {
    var content = document.getElementById("content");
    var made = template && document.importNode(template.content, true);
    var toast = made && made.querySelector("[data-toast]");
    if (!content || !toast) {
      return null;
    }
    if (words) {
      toast.querySelector(".toast-text").textContent = words;
    }
    var last = null;  // the region of the last one shown: what follows it is over it
    content.querySelectorAll("[data-toast]").forEach(function (shown) {
      if (shown.closest("dialog")) {
        return;
      }
      last = shown.nextElementSibling;
      if (!stays(shown)) {
        dismiss(shown, last);
      }
    });
    if (last) {
      last.after(made);
    } else {
      content.prepend(made);
    }
    setUpToast(toast);
    return toast;
  }

  // WCAG 2.4.11: the floating toast never covers the control that has the focus. A success or info
  // toast goes when the focus lands on a control under it; under one that stays until it is
  // closed, the control comes into view below it. Only controls count, not a container that
  // takes the focus (main, a dialog: they would always lie under it), and never a toast in a dialog
  // or one of the page while a dialog is open over it (review of plan 11, C1).
  var CONTROLS = "a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex='-1'])";
  function underToast(target) {
    if (!target.matches(CONTROLS) || !document.querySelector("[data-toast]")) {
      return;
    }
    var openDialog = document.querySelector("dialog[open]");
    var place = target.getBoundingClientRect();
    Array.prototype.forEach.call(document.querySelectorAll("[data-toast]"), function (toast) {
      if (toast.contains(target) || target.contains(toast) || toast.closest("dialog") ||
          toast.classList.contains("is-leaving") || (openDialog && !openDialog.contains(toast))) {
        return;
      }
      var box = toast.getBoundingClientRect();
      if (box.left >= place.right || place.left >= box.right || box.top >= place.bottom || place.top >= box.bottom) {
        return;
      }
      if (stays(toast)) {
        // Only a keyboard's focus: a mouse press must not move the control from under the pointer.
        if (target.matches(":focus-visible")) {
          target.scrollIntoView({ block: "center" });
        }
      } else {
        dismiss(toast, toast.nextElementSibling);
      }
    });
  }
  document.addEventListener("focusin", function (event) {
    if (event.target instanceof Element) {
      underToast(event.target);
    }
  });

  // ?saved= (the toast is shown) and ?key= (the key was taken from the server once) leave the address.
  function forgetSaved() {
    var url = new URL(window.location.href);
    if (!url.searchParams.has("saved") && !url.searchParams.has("key")) {
      return;
    }
    url.searchParams.delete("saved");
    url.searchParams.delete("key");
    window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
  }

  function onSubmit(event) {
    var form = event.target;
    // The attribute, not form.method: a field named "method" would stand in for the property.
    if (event.defaultPrevented || (form.getAttribute("method") || "").toLowerCase() !== "post") {
      return;
    }
    var before = sent.get(form);
    if (before && before.by === event.submitter && Date.now() - before.at < SENT_HOLDS) {
      event.preventDefault();
      return;
    }
    sent.set(form, { at: Date.now(), by: event.submitter });
    if (document.body.classList.contains("shell")) {
      keepPlace();
    }
  }

  function keepPlace() {
    try {
      sessionStorage.setItem(PLACE_KEY, JSON.stringify({ path: window.location.pathname, y: window.scrollY,
                                                         at: Date.now() }));
    } catch (e) { /* storage refused (a private window): the answer starts at the top */ }
  }

  // The kept position if it belongs to this page and is fresh, else null; read once, then gone.
  function keptPlace() {
    var place;
    try {
      var stored = sessionStorage.getItem(PLACE_KEY);
      sessionStorage.removeItem(PLACE_KEY);
      place = JSON.parse(stored);
    } catch (e) {
      return null;
    }
    var age = place ? Date.now() - place.at : NaN;
    if (!place || place.path !== window.location.pathname || !(age >= 0 && age < PLACE_HOLDS) ||
        typeof place.y !== "number" || !isFinite(place.y)) {
      return null;
    }
    return place.y;
  }

  // Deferred, this runs once the page is parsed and styled, mostly before its first frame. The
  // jump is instant (no smooth scrolling, also with prefers-reduced-motion). The page grows or
  // shrinks after it (its fonts, the fields another script folds away, the drawing of a flow): it
  // goes there again each time, for two seconds, unless the reader began to do something.
  function restorePlace() {
    var y = keptPlace();
    if (y === null) {
      return;
    }
    window.scrollTo(0, y);
    if (!window.ResizeObserver || document.querySelector(".secret-card[data-secret]")) {  // a key shown once stays in view
      return;
    }
    var again = new ResizeObserver(function () { window.scrollTo(0, y); });
    function leave() { again.disconnect(); }
    ["wheel", "touchstart", "mousedown", "keydown"].forEach(function (one) {
      window.addEventListener(one, leave, { once: true, passive: true, capture: true });
    });
    again.observe(document.body);
    window.setTimeout(leave, 2000);
  }

  // --- dialogs ---------------------------------------------------------------------------------

  // A same-site path only: a row's address for its dialog's form. As the server's safe_next: no //, no backslash, and
  // no whitespace or control character (a browser drops a tab or a line break: "/<tab>/host" reads "//host").
  function isPath(value) {
    return typeof value === "string" && value.charAt(0) === "/" && value.charAt(1) !== "/" && value.indexOf("\\") < 0
      && !/[\s\u0000-\u001f\u007f]/.test(value);
  }

  // The row's values go into the dialog its button opens (move-workflow, delete-workflow).
  function fillDialog(dialog, trigger) {
    var action = trigger.getAttribute("data-dialog-action");
    var form = dialog.querySelector("form[data-dialog-form]");
    if (form && isPath(action)) {
      form.setAttribute("action", action);
    }
    var name = trigger.getAttribute("data-dialog-name");
    if (name !== null) {
      dialog.querySelectorAll("[data-dialog-name]").forEach(function (slot) {
        slot.textContent = name;
      });
    }
    var value = trigger.getAttribute("data-dialog-value");
    var choice = dialog.querySelector("select[data-dialog-value]");
    if (choice && value !== null) {
      choice.value = value;
      if (choice.value !== value) {
        choice.selectedIndex = -1;  // its project is not a choice (a workflow granted alone): pick one (required)
      }
    }
  }

  function focusInDialog(dialog) {
    var target = dialog.querySelector("form:not([method='dialog']) [aria-invalid='true']") ||
      dialog.querySelector("form:not([method='dialog']) :is(input:not([type='hidden']), select, textarea)") ||
      dialog.querySelector("[data-dialog-close]");
    if (target) {
      target.focus();
    }
  }

  // The row a dialog belongs to (data-dialog-return), for a dialog the address opened: an item of
  // the row's menu that came here. The row comes into view behind the dialog, and the focus goes
  // back to its menu's button when the dialog closes.
  function returnOf(dialog) {
    var row = document.getElementById(dialog.getAttribute("data-dialog-return") || "");
    if (!row) {
      return null;
    }
    row.scrollIntoView({ block: "center" });
    return row.querySelector("[data-menu-button]");
  }

  // `from`: the button that opened it (null: the address or a refused form).
  function openDialog(dialog, from) {
    if (dialog.open) {
      return;
    }
    if (from) {
      fillDialog(dialog, from);
    }
    var menu = from && from.closest("[data-menu]");
    dialog.flowyardReturn = menu ? menu.querySelector("[data-menu-button]") : from || returnOf(dialog) ||
      document.querySelector("[data-dialog='" + dialog.id + "']");  // the button that opens it
    dialog.showModal();
    focusInDialog(dialog);
  }

  function dialogClosed(event) {
    var dialog = event.target;
    var back = dialog.flowyardReturn || document.getElementById("content");
    dialog.flowyardReturn = null;
    if (window.location.hash === "#" + dialog.id) {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    }
    if (back && back.isConnected) {
      back.focus({ preventScroll: true });
    }
  }

  function dialogOfAddress() {
    var target = null;
    try {
      var name = decodeURIComponent(window.location.hash.slice(1));
      target = name && document.getElementById(name);
    } catch (e) { /* a broken %-escape in the address names nothing */ }
    if (target && target.matches("dialog.reveal")) {
      openDialog(target, null);
      if (document.readyState !== "complete") {
        // Once the page has loaded, the browser focuses the element the address names, the
        // dialog itself; the focus goes on to its field.
        window.addEventListener("load", function () {
          if (target.open && document.activeElement === target) {
            focusInDialog(target);
          }
        }, { once: true });
      }
    }
  }

  function setUpDialogs() {
    document.querySelectorAll("dialog").forEach(function (dialog) {
      dialog.addEventListener("close", dialogClosed);
    });
    document.addEventListener("click", function (event) {
      var trigger = cameFrom(event, "[data-dialog]");
      var close = cameFrom(event, "[data-dialog-close]");
      if (trigger) {
        var dialog = document.getElementById(trigger.getAttribute("data-dialog"));
        if (dialog && dialog.tagName === "DIALOG") {
          event.preventDefault();
          openDialog(dialog, trigger);
        }
      } else if (close && close.closest("dialog[open]")) {
        event.preventDefault();
        close.closest("dialog").close();
      }
    });
    window.addEventListener("hashchange", dialogOfAddress);
    var refused = document.querySelector("dialog.is-open");
    if (refused) {
      openDialog(refused, null);
    } else {
      dialogOfAddress();
    }
    problemsIntoDialog(refused);
    toastIntoDialog(document.querySelector("dialog[open]"));
  }

  // The reasons of a refused form that no field of its dialog says go in under the dialog's heading; at the top of the
  // page the dialog covers them (audit of 24. 12. 2026: a wrong file came back as an empty form without a word).
  function problemsIntoDialog(dialog) {
    var box = document.querySelector("#content .problems");
    var head = dialog && dialog.querySelector(".dialog-head");
    if (!box || !head || box.closest("dialog")) {
      return;
    }
    var atFields = Array.prototype.map.call(dialog.querySelectorAll(".field-error p"), function (one) {
      return one.textContent;
    });
    var unsaid = false;
    box.querySelectorAll("li").forEach(function (item) {
      unsaid = unsaid || atFields.indexOf(item.textContent) < 0;
      var link = item.querySelector("a");
      if (link && !dialog.querySelector("[id='" + link.getAttribute("href").slice(1) + "']")) {
        link.replaceWith(link.textContent);  // it leads nowhere, or out of the dialog
      }
    });
    if (unsaid) {
      head.after(box);
    }
  }

  // The toast of a page that came back with its dialog open goes into the dialog, with its live
  // region (filled a moment later, so it is announced from there).
  function toastIntoDialog(dialog) {
    var toast = document.querySelector("[data-toast]");
    var head = dialog && dialog.querySelector(".dialog-head");
    if (!toast || !head) {
      return;
    }
    var region = toast.nextElementSibling;
    head.after(toast);
    if (region && region.hasAttribute("data-toast-announce")) {
      toast.after(region);
    }
    toast.classList.add("is-in-dialog");
  }

  // --- the menu of a row ----------------------------------------------------------------------

  function element(tag, className, attributes) {
    var made = document.createElement(tag);
    made.className = className;
    Object.keys(attributes).forEach(function (name) {
      made.setAttribute(name, attributes[name]);
    });
    return made;
  }

  // row_menu_light: the button ⋯ and the menu made from the row's actions,
  // which then leave the row; the icon comes from the page's <template id="menu-icon">.
  function buildMenu(actions, icon) {
    var key = actions.getAttribute("data-menu-from");
    var label = actions.getAttribute("aria-label") || "";
    var button = element("button", "btn icon ghost more-button", { type: "button", "data-menu-button": "",
      "aria-haspopup": "menu", "aria-expanded": "false", "aria-controls": "menu-" + key, "aria-label": label });
    if (icon) {
      button.appendChild(icon.content.cloneNode(true));
    }
    var menu = element("div", "more-menu", { role: "menu", id: "menu-" + key, "aria-label": label });
    menu.hidden = true;
    Array.prototype.forEach.call(actions.children, function (action) {
      if (action.hasAttribute("data-menu-line")) {
        menu.appendChild(element("div", "menu-line", { role: "separator" }));
        return;
      }
      var item = action.cloneNode(true);
      item.className = "menu-item" + (item.hasAttribute("data-danger") ? " menu-danger" : "");
      item.removeAttribute("data-danger");
      item.setAttribute("role", "menuitem");
      item.setAttribute("tabindex", "-1");
      menu.appendChild(item);
    });
    var more = actions.parentElement;
    more.setAttribute("data-menu", "");
    more.replaceChildren(button, menu);
  }

  function buildMenus() {
    var icon = document.getElementById("menu-icon");
    document.querySelectorAll("[data-menu-from]").forEach(function (actions) {
      buildMenu(actions, icon);
    });
  }

  function itemsOf(menu) {
    return Array.prototype.slice.call(menu.querySelectorAll("[role='menuitem']"));
  }

  function menuOf(button) {
    return document.getElementById(button.getAttribute("aria-controls"));
  }

  // The card or row of an open menu lies over its neighbours (glass.css): :has() says so where the browser has it,
  // this class where it has not (Firefox ESR 115).
  function liftFor(button, open) {
    var holder = button.closest(".card, .workflow-row");
    if (holder) {
      holder.classList.toggle("has-open-menu", open);
    }
  }

  function closeMenu(button, giveFocus) {
    var menu = menuOf(button);
    if (!menu || menu.hidden) {
      return;
    }
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    liftFor(button, false);
    if (giveFocus) {
      button.focus();
    }
  }

  function closeAll(except) {
    document.querySelectorAll("[data-menu-button][aria-expanded='true']").forEach(function (button) {
      if (button !== except) {
        closeMenu(button, false);
      }
    });
  }

  function openMenu(button, last) {
    var menu = menuOf(button);
    if (!menu) {
      return;
    }
    closeAll(button);
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    liftFor(button, true);
    var items = itemsOf(menu);
    if (items.length) {
      items[last ? items.length - 1 : 0].focus();
    }
  }

  // The focus along the items of a menu (from none: to the first, or up to the last).
  var ALONG = ["ArrowDown", "ArrowUp", "Home", "End"];
  function moveAlong(items, key) {
    var last = items.length - 1;
    var at = items.indexOf(document.activeElement);
    items[{ Home: 0, End: last, ArrowDown: at < last ? at + 1 : 0, ArrowUp: at > 0 ? at - 1 : last }[key]].focus();
  }

  function onMenuKey(event) {
    var button = event.target.closest("[data-menu-button]");
    if (button) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        openMenu(button, event.key === "ArrowUp");
      }
      return;
    }
    var menu = event.target.closest("[role='menu']");
    var owner = menu && menu.closest("[data-menu]");
    var opener = owner && owner.querySelector("[data-menu-button]");
    if (!opener) {
      return;
    }
    if (ALONG.indexOf(event.key) >= 0) {
      event.preventDefault();
      moveAlong(itemsOf(menu), event.key);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(opener, true);
    } else if (event.key === "Tab") {
      closeMenu(opener, true); // the Tab goes on from the button
    }
  }

  function setUpMenus() {
    document.addEventListener("click", function (event) {
      var button = cameFrom(event, "[data-menu-button]");
      if (button) {
        if (button.getAttribute("aria-expanded") === "true") {
          closeMenu(button, false);
        } else {
          openMenu(button, false);
        }
        return;
      }
      var item = cameFrom(event, "[role='menuitem']");
      var owner = item && item.closest("[data-menu]");
      closeAll(null);
      if (owner && !item.hasAttribute("data-dialog")) {
        owner.querySelector("[data-menu-button]").focus();
      }
    });
    document.addEventListener("keydown", onMenuKey);
    document.addEventListener("focusout", function (event) {
      var owner = cameFrom(event, "[data-menu]");
      if (owner && event.relatedTarget && !owner.contains(event.relatedTarget)) {
        closeMenu(owner.querySelector("[data-menu-button]"), false);
      }
    });
  }

  // --- Run's menu on the workflow's page (plan 28) ---------------------------------------------------
  // A details element (it opens without a script); here its first item takes the focus, the arrows move
  // along it, Escape closes it back to its button, and a click elsewhere closes it.

  function runItems(menu) {
    return Array.prototype.slice.call(menu.querySelectorAll(".run-menu-list button, .run-menu-list a"));
  }

  function setUpRunMenus() {
    document.querySelectorAll("[data-run-menu]").forEach(function (menu) {
      menu.addEventListener("toggle", function () {
        if (menu.open && runItems(menu).length) {
          runItems(menu)[0].focus();
        }
      });
    });
    document.addEventListener("keydown", function (event) {
      var menu = cameFrom(event, "[data-run-menu][open]");
      if (!menu) {
        return;
      }
      var items = runItems(menu);
      if (event.key === "Escape") {
        event.preventDefault();
        menu.open = false;
        menu.querySelector("summary").focus();
      } else if (items.length && ALONG.indexOf(event.key) >= 0) {
        event.preventDefault();
        moveAlong(items, event.key);
      }
    });
    document.addEventListener("focusout", function (event) {  // Tab past its last item closes it (review, minor 6)
      var menu = cameFrom(event, "[data-run-menu][open]");
      if (menu && event.relatedTarget && !menu.contains(event.relatedTarget)) {
        menu.open = false;
      }
    });
    document.addEventListener("click", function (event) {
      document.querySelectorAll("[data-run-menu][open]").forEach(function (menu) {
        if (!menu.contains(event.target)) {
          menu.open = false;
        }
      });
    });
  }

  // --- Run answers in a window (plan 28b; the owner, 30. 11.) ------------------------------------------
  // The page's Run starts the run through the API and follows it here: running, then how it ended, with a link to
  // the run. The window can be closed meanwhile; the end then comes as a toast. Without JavaScript the form opens
  // the run's page as before.

  function words(box, name, values) {
    return (box.getAttribute("data-text-" + name) || "").replace(/\{(\w+)\}/g, function (all, key) {
      return values && values[key] !== undefined ? values[key] : all;
    });
  }

  function stepName(run) {
    var nodes = (run.definition && run.definition.nodes) || [];
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].id === run.error_step) {
        return nodes[i].name;
      }
    }
    return run.error_step;
  }

  function seconds(ms) {  // under a second in ms, so a quick run never says "0 s"
    var lang = document.documentElement.lang || "en";
    return ms < 1000 ? Math.round(ms).toLocaleString(lang) + " ms"
      : (ms / 1000).toLocaleString(lang, { maximumFractionDigits: 1 }) + " s";
  }

  function ended(box, run) {
    if (run.status === "waiting") {  // Approval, or the step Form: nothing failed, somebody is asked
      return { text: words(box, "waiting", { name: (run.approval && run.approval.step) || "…" }), level: "info" };
    }
    if (run.status === "success") {
      return { text: words(box, "success", { duration: seconds(run.duration_ms || 0) }), level: "success" };
    }
    if (run.status === "canceled") {
      return { text: words(box, "canceled"), level: "error" };
    }
    if (run.error_step && run.error) {
      return { text: words(box, "error", { step: stepName(run), message: run.error || "" }), level: "error" };
    }
    return { text: run.error ? words(box, "failed", { message: run.error }) : words(box, "failed-plain"), level: "error" };
  }

  function say(text, words) {  // a live region speaks again only when its words change (review of plan 28b)
    if (text.textContent !== words) {
      text.textContent = words;
    }
  }

  // Follow the run `runId` until it ends; while it is the window's run (dialog.dataset.run) the window says how it
  // goes, else (closed, or another run started since) its end comes as a toast. A run gone, or no right to see it,
  // ends the following with a sentence; a server or network error tries again more slowly, a few times.
  function follow(dialog, box, runId, address) {
    var text = dialog.querySelector("[data-run-result-text]");
    var link = dialog.querySelector("[data-run-result-link]");
    var failures = 0;
    dialog.dataset.run = String(runId);
    link.href = address;
    link.hidden = false;
    function current() {
      return dialog.open && dialog.dataset.run === String(runId);
    }
    function finish(level, words) {
      if (current()) {
        say(text, words);
      } else {
        showToast(document.querySelector("template[data-run-toast='" + level + "']"), words);
      }
    }
    function look() {
      fetch("/api/v1/runs/" + runId, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (answer) {
          if ([401, 403, 404].indexOf(answer.status) >= 0) {
            finish("error", words(box, "lost"));
            return;
          }
          if (!answer.ok) {
            throw new Error(String(answer.status));
          }
          return answer.json().then(function (run) {
            failures = 0;
            if (run.status === "queued" || run.status === "running") {
              if (current()) {
                say(text, words(box, run.status === "queued" ? "queued" : "running"));
              }
              window.setTimeout(look, 1000);
              return;
            }
            var end = ended(box, run);
            finish(end.level, end.text);
          });
        })
        .catch(function () {
          failures += 1;
          if (failures > 5) {
            finish("error", words(box, "lost"));
          } else {
            window.setTimeout(look, 1000 * Math.pow(2, failures));
          }
        });
    }
    look();
  }

  function startRun(form, environment) {
    var dialog = document.getElementById("run-result");
    var box = dialog.querySelector(".run-result");
    var text = dialog.querySelector("[data-run-result-text]");
    var link = dialog.querySelector("[data-run-result-link]");
    var buttons = form.querySelectorAll("button");
    var action = form.getAttribute("action");
    function setDisabled(off) {
      Array.prototype.forEach.call(buttons, function (button) { button.disabled = off; });
    }
    setDisabled(true);
    var menu = form.closest("[data-run-menu]");
    if (menu) {
      menu.open = false;
    }
    dialog.dataset.run = "";
    say(text, words(box, "running"));
    link.hidden = true;
    if (!dialog.open) {
      dialog.flowyardReturn = menu ? menu.querySelector("summary") : form.querySelector("button");
      dialog.showModal();
    }
    fetch("/api/v1" + action, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-Flowyard": "1" },
      body: JSON.stringify({ environment: environment })
    }).then(function (answer) {
      if (answer.status === 401) {
        window.location.reload();  // the session is over: to the sign-in, and back here
        return null;
      }
      return answer.json().catch(function () { return {}; }).then(function (body) {
        setDisabled(false);
        if (answer.status === 202 && body.id) {
          follow(dialog, box, body.id, action + "/" + body.id);
        } else {
          var said = (body.problems && body.problems[0] && body.problems[0].message) || body.message;
          say(text, said ? words(box, "refused", { message: said }) : words(box, "refused-plain"));
        }
      });
    }).catch(function () {  // sent, and no answer came: it may run all the same
      setDisabled(false);
      say(text, words(box, "no-answer"));
    });
  }

  // Runs: the editor's tab Runs, loaded anew each time the window opens (plan 28c) and gone when it closes: it went on
  // asking for the runs out of sight. replace(): each of its addresses was a step of the page's own history.
  function setUpRunsFrame() {
    var dialog = document.getElementById("runs-window");
    var frame = dialog && dialog.querySelector(".runs-frame");
    var opener = document.querySelector("[data-dialog='runs-window']");
    var address = frame && frame.getAttribute("data-src");
    if (!opener || !isPath(address)) {  // a path of this site only (CodeQL review of 7./8. 12.)
      return;
    }
    opener.addEventListener("click", function () {
      frame.contentWindow.location.replace(address);
    }, true);
    dialog.addEventListener("close", function () {
      frame.contentWindow.location.replace("about:blank");
    });
    frame.addEventListener("load", function () {
      if (dialog.open && !frame.contentDocument) {
        window.location.reload();  // no session any more: the sign-in lets nobody frame it
      }
    });
  }

  function setUpRunWindow() {
    setUpRunsFrame();
    if (!document.getElementById("run-result")) {
      return;
    }
    document.querySelectorAll("form.run-start, [data-run-menu] form").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var chosen = event.submitter && event.submitter.name === "environment" ? event.submitter.value : null;
        var field = form.querySelector("input[name='environment']");
        startRun(form, chosen || (field ? field.value : "uat"));
      });
    });
  }

  // --- a key shown once -------------------------------------------------------------------------

  function said(button, words) {
    var card = button.closest("[data-secret]") || document;
    var status = card.querySelector("[data-copy-status]");
    if (status && words) {
      status.textContent = words;
    }
  }

  function copy(button) {
    var field = document.getElementById(button.getAttribute("data-copy"));
    if (!field) {
      return;
    }
    function byHand() {
      field.focus();
      field.select();
      said(button, button.getAttribute("data-copy-failed"));
    }
    if (!navigator.clipboard || !window.isSecureContext) {
      byHand();
      return;
    }
    navigator.clipboard.writeText(field.value).then(function () {
      said(button, button.getAttribute("data-copied"));
    }, byHand);
  }

  function showSecret(card) {
    if (card.isConnected) {
      card.scrollIntoView({ block: "nearest" });
    }
  }

  // --- the name of a workflow being imported (the owner, 7. 12.) -------------------------------------------------

  // A file chosen in Import a workflow: its name goes into the field Name, unless something else was typed there; a
  // file that cannot be read leaves the field as it is (the server says what is wrong with the file).
  function setUpImportName() {
    document.querySelectorAll("[data-import-file]").forEach(function (picker) {
      var field = picker.form && picker.form.querySelector("[data-import-name]");
      if (!field || !window.FileReader) {
        return;
      }
      var offered = "";
      // input: a file chosen fires it as change does (app.js listens to no change event: tests/test_forms.py)
      picker.addEventListener("input", function () {
        var file = picker.files && picker.files[0];
        if (!file) {
          return;
        }
        var reader = new FileReader();
        reader.onload = function () {
          var name;
          try {
            name = JSON.parse(String(reader.result)).name;
          } catch (error) {
            return;
          }
          if (typeof name === "string" && name && (!field.value || field.value === offered)) {
            field.value = name.slice(0, 200);
            offered = field.value;
          }
        };
        reader.readAsText(file);
      });
    });
  }

  function setUpSecrets() {
    var card = document.querySelector(".secret-card[data-secret]");  // a key just made, not one that stands on the page
    var title = card && card.querySelector("h2[tabindex='-1']");
    if (title && !document.querySelector("dialog[open]")) {
      // The page came for this key: the focus on its heading, so a screen reader says it is here.
      title.focus({ preventScroll: true });
    }
    if (card) {
      showSecret(card);
      if (document.fonts) {
        document.fonts.ready.then(function () {
          showSecret(card);
        });
      }
    }
    document.addEventListener("click", function (event) {
      var button = cameFrom(event, "[data-copy]");
      if (button) {
        copy(button);
      }
    });
    // Left for another page: the key goes, also from a copy of this page the browser keeps for Back.
    window.addEventListener("pagehide", function () {
      document.querySelectorAll(".secret-card[data-secret]").forEach(function (card) {
        card.remove();
      });
    });
  }

  var COLOR_SETTLES = 80; // ms without a new choice before the preview asks for its colour
  var COLOR_CODE = /^#[0-9a-f]{6}$/i;

  function setUpColorPreview(preview) {
    var picker = document.getElementById(preview.getAttribute("data-color-preview"));
    var tile = preview.querySelector(".tile");
    var code = preview.querySelector(".color-code");
    var sheet = null;
    var asked = "";
    var timer = 0;
    if (!picker || !tile || !code) {
      return;
    }
    function show() {
      var color = COLOR_CODE.test(picker.value) ? picker.value.slice(1).toLowerCase() : "";
      if (!color || color === asked) {
        return;
      }
      asked = color;
      var next = document.createElement("link");
      next.rel = "stylesheet";
      next.href = "/project-colors.css?c=" + color;
      next.addEventListener("load", function () {
        if (asked !== color) {
          next.remove(); // a later choice is on its way
          return;
        }
        tile.className = "tile pc-" + color;
        code.textContent = "#" + color;
        preview.hidden = false;
        if (sheet) {
          sheet.remove();
        }
        sheet = next;
      });
      document.head.appendChild(next);
    }
    picker.addEventListener("input", function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(show, COLOR_SETTLES);
    });
    show();
  }

  // A list with a filter above it (data-filter-list="<the list's id>", the projects and workflows of
  // a key): what is typed is looked for in each item's data-filter-text. A workflow stays when it
  // matches; a project stays when its name matches (then with all its workflows) or one of its
  // workflows does. Without JavaScript the filter is hidden (noscript.css) and the whole list stands.
  function filterList(event) {
    var box = event.target;
    if (!box.matches || !box.matches("[data-filter-list]")) {
      return;
    }
    var list = document.getElementById(box.getAttribute("data-filter-list"));
    if (!list) {
      return;
    }
    var wanted = box.value.trim().toLowerCase();
    var has = function (item) {
      return !wanted || item.getAttribute("data-filter-text").indexOf(wanted) !== -1;
    };
    var shownCount = 0;
    Array.prototype.forEach.call(list.children, function (project) {
      var named = has(project);
      var someWorkflow = false;
      project.querySelectorAll("li[data-filter-text]").forEach(function (workflow) {
        var shown = named || has(workflow);
        workflow.hidden = !shown;
        someWorkflow = someWorkflow || (shown && !named);
        shownCount += shown ? 1 : 0;
      });
      project.hidden = !(named || someWorkflow);
      shownCount += project.hidden ? 0 : 1;
    });
    var status = document.getElementById(box.getAttribute("data-filter-status") || "");
    if (status) {
      status.textContent = wanted ? box.getAttribute("data-filter-says").replace("{count}", shownCount) : "";
    }
  }

  // Enter in such a filter only filters: it must not send the dialog's form (make the key).
  function keepFilterFromSubmitting(event) {
    if (event.key === "Enter" && event.target.matches && event.target.matches("[data-filter-list]")) {
      event.preventDefault();
    }
  }

  // --- the side panel folds in place (review of plans 51-54, M12) -------------------------------

  // Folded, it unfolds whole under the mouse or a keyboard's focus, over the page (the owner, 7. 12.); not right
  // after Fold while the mouse is still on it: then only once the mouse has left it.
  var peekHeld = false;
  var peekTimer = null;
  function setUpPeek() {
    var panel = document.querySelector(".sidebar");
    if (!panel) {
      return;
    }
    var body = document.body;
    panel.addEventListener("mouseenter", function () {
      if (!body.classList.contains("sidebar-folded") || peekHeld) {
        return;
      }
      peekTimer = window.setTimeout(function () { body.classList.add("sidebar-peek"); }, 120);  // not in passing
    });
    panel.addEventListener("mouseleave", function () {
      window.clearTimeout(peekTimer);
      peekHeld = false;
      if (!panel.matches(":focus-within") || !panel.querySelector(":focus-visible")) {
        body.classList.remove("sidebar-peek");
      }
    });
    panel.addEventListener("focusin", function () {
      if (body.classList.contains("sidebar-folded") && panel.querySelector(":focus-visible")) {
        body.classList.add("sidebar-peek");
      }
    });
    panel.addEventListener("focusout", function (event) {
      if (!panel.contains(event.relatedTarget) && !panel.matches(":hover")) {
        body.classList.remove("sidebar-peek");
      }
    });
  }

  // The choice is saved as the form would save it, but the page stays: a form half filled on it is kept. Without
  // an answer (offline, refused) the click goes through as it would without JavaScript.
  function foldInPlace(event) {
    var form = event.target;
    var choice = form.querySelector("input[name=sidebar]");
    var button = form.querySelector(".sidebar-toggle");
    if (!choice || !button || !window.fetch) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();  // nothing to keep the place for: the page does not go
    var folding = choice.value === "folded";
    var chosen = new URLSearchParams(new FormData(form));
    chosen.set("next", "/healthz");  // where a choice that is saved leads: little to load, and never the sign-in
    fetch(form.getAttribute("action"), { method: "POST", body: chosen, credentials: "same-origin" }).then(function (answer) {
      if (!answer.ok || new URL(answer.url).pathname !== "/healthz") {
        throw new Error("refused");
      }
      document.body.classList.toggle("sidebar-folded", folding);
      document.body.classList.remove("sidebar-peek");
      peekHeld = folding;  // the mouse is on the panel's button: it stays folded until the mouse leaves
      choice.value = folding ? "expanded" : "folded";
      var words = button.getAttribute(folding ? "data-expand-words" : "data-fold-words");
      button.setAttribute("aria-label", words);
      button.setAttribute("title", words);
      document.querySelectorAll("[data-fold-title]").forEach(function (link) {
        if (folding) {
          link.setAttribute("title", link.getAttribute("data-fold-title"));
        } else {
          link.removeAttribute("title");
        }
      });
    }).catch(function () {
      form.removeEventListener("submit", foldInPlace);
      button.click();
    });
  }

  window.flowyard = { showToast: showToast };
  // A page prepared ahead (prerendered: web/speculation.py) starts only once it is shown: it takes the place kept,
  // drops ?saved= from the address and starts its toasts then, not while nobody sees it.
  if (document.prerendering) {
    document.documentElement.classList.add("waiting");  // its content comes in once shown (motion.css)
    document.addEventListener("prerenderingchange", startPage, { once: true });
  } else {
    startPage();
  }

  function startPage() {
    document.documentElement.classList.remove("waiting");
    restorePlace();
    document.addEventListener("submit", onSubmit);
    window.addEventListener("pageshow", function () {
      sent = new WeakMap();  // brought back by Back: nothing is on its way
    });
    document.addEventListener("input", filterList);
    document.addEventListener("keydown", keepFilterFromSubmitting);
    document.querySelectorAll("[data-toast]").forEach(setUpToast);
    // app.css lets a toast fade by itself while this mark is missing: app.js did not load, or broke
    // before its toasts were set up (they would float for good).
    document.documentElement.setAttribute("data-js", "");
    forgetSaved();
    buildMenus();
    setUpDialogs();
    setUpMenus();
    setUpRunMenus();
    setUpRunWindow();
    setUpSecrets();
    setUpImportName();
    document.querySelectorAll("[data-color-preview]").forEach(setUpColorPreview);
    document.querySelectorAll(".sidebar-toggle-form").forEach(function (form) {
      form.addEventListener("submit", foldInPlace);
    });
    setUpPeek();
  }
})();
