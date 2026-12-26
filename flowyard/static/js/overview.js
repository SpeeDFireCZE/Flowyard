// SPDX-License-Identifier: AGPL-3.0-or-later
// The pages with a list of workflows (the overview and a project's page; loaded with defer after
// app.js, no dependencies). Without it the filters are a GET form with the button "Filter", and a
// row has a link to its workflow's page instead of its menu.
//  - The list is redrawn in place: a change of a select, the search 300 ms after the last key,
//    or Enter fetch the same address with &fragment=list (web/overview.py) and put what comes into
//    [data-list]. The address bar takes the list's address (data-here) with
//    history.replaceState, so a reload, a link and the way back show the same list; the page does
//    not move (a shorter list keeps the height that holds the place) and the focus stays in the
//    field; the live region after the filters
//    ([data-list-status]) says the count. Only the answer to the latest change is shown. If the
//    list cannot be loaded the old one stays, and the toast of <template id="list-error"> says so;
//    a signed-out session loads the page itself, which goes on to sign-in.
//  - The tag select offers the tags of the list as shown: the list brings them
//    (<template data-tag-options>, the chosen one marked). After a change of the project the
//    fetch says so (&changed=project), and a tag the new project does not have is dropped from
//    the list, its address and the select.
//  - The forms that come back to the list (data-list-next: New workflow, the rows' dialogs, the
//    theme switch) come back to the list as it is now shown, and so does a link to the page with
//    a dialog drawn by its address (a[data-list-link=<its parameter>]: the choice of New member).
// The menu of a row is app.js's, as on every page with rows.
(function () {
  "use strict";

  var QUIET_FOR = 300; // ms after the last key in the search before the list is fetched
  var ANNOUNCE_AFTER = 100; // ms: an emptied live region before its new words, so they are said again

  var form = document.querySelector("form[data-filters]");
  var list = document.querySelector("[data-list]");
  var sizeChosen = false; // a change of the size had the focus: it gets it back after the redraw
  var status = document.querySelector("[data-list-status]");
  var timer = null;
  var pending = null; // the AbortController of the fetch in progress
  var latest = 0; // the number of the latest change: only its answer is shown
  var projectChanged = false; // the project changed since a list was last shown

  function listAddress() {
    var query = new URLSearchParams();
    // The size of the pages at the bottom of the list is a field of this form too (plan 50), sent always: a size
    // left out would be the browser's remembered one (the server leaves the default out of the address it shows).
    new FormData(form).forEach(function (value, name) {
      if (typeof value === "string" && value.trim() !== "") {
        query.append(name, value);
      }
    });
    // The attribute, not form.action: a field named "action" would stand in for the property.
    var path = new URL(form.getAttribute("action") || window.location.pathname, window.location.href).pathname;
    var search = query.toString();
    return path + (search ? "?" + search : "");
  }

  function announce(words) {
    if (!status) {
      return;
    }
    status.textContent = "";
    window.setTimeout(function () {
      status.textContent = words;
    }, ANNOUNCE_AFTER);
  }

  // The list that could not be loaded is loaded now, or fails anew: what was said before goes.
  function forgetError() {
    document.querySelectorAll("[data-list-error-toast]").forEach(function (old) {
      var region = old.nextElementSibling;
      if (region && region.hasAttribute("data-toast-announce")) {
        region.remove();
      }
      old.remove();
    });
  }

  function showError() {
    var template = document.getElementById("list-error");
    var main = document.getElementById("content");
    if (!template || !main) {
      return;
    }
    forgetError();
    var parts = template.content.cloneNode(true);
    var toast = parts.querySelector("[data-toast]");
    if (!toast) {
      return;
    }
    toast.setAttribute("data-list-error-toast", "");
    main.insertBefore(parts, main.firstChild);
    if (window.flowyard && window.flowyard.setUpToast) {
      window.flowyard.setUpToast(toast);
    }
  }

  function settle() {
    list.classList.remove("is-loading");
    list.removeAttribute("aria-busy");
  }

  // The list of the answer, or null when the answer is something else (an error page).
  function listOf(text) {
    var found = new DOMParser().parseFromString(text, "text/html").querySelector("[data-list]");
    return found && found.id === list.id ? found : null;
  }

  // A shorter list would end the page above where it is scrolled to, and the browser would move
  // the page up under the reader. So the list holds its old height while its rows change, then
  // gives up what the page does not need to stay where it is (until the next redraw).
  function putInPlace(fresh) {
    var y = window.scrollY;
    list.style.minHeight = list.offsetHeight + "px";
    // A copy of the live list of nodes first: each one leaves `fresh` as it moves into the page.
    list.replaceChildren.apply(list, Array.prototype.slice.call(fresh.childNodes));
    var spare = document.documentElement.scrollHeight - (y + window.innerHeight);
    var held = list.offsetHeight - Math.max(spare, 0);
    list.style.minHeight = held > 0 ? held + "px" : "";
    if (window.scrollY !== y) {
      window.scrollTo(0, y);
    }
    var here = fresh.getAttribute("data-here") || listAddress();
    list.setAttribute("data-here", here);
    window.history.replaceState(window.history.state, "", here);
    document.querySelectorAll("input[data-list-next]").forEach(function (field) {
      field.value = here;
    });
    // The link to the choice of New member (?members=1) keeps the list as it is shown too.
    document.querySelectorAll("a[data-list-link]").forEach(function (link) {
      var address = new URL(here, window.location.href);
      address.searchParams.set(link.getAttribute("data-list-link"), link.getAttribute("data-list-value") || "1");
      address.hash = new URL(link.href).hash;
      link.href = address.pathname + address.search + address.hash;
    });
    var count = list.querySelector("[data-list-count]");
    announce(count ? count.textContent.trim() : "");
  }

  // The options the shown list brought go into the tag select (only when they differ: an open
  // select keeps its options), the chosen one chosen.
  function refreshTags() {
    var template = list.querySelector("template[data-tag-options]");
    var select = form.querySelector("select[name='tag']");
    if (!template || !select) {
      return;
    }
    var fresh = template.content.cloneNode(true);
    var marked = fresh.querySelector("option[selected]");
    var value = marked ? marked.value : "";
    if (optionsText(fresh.querySelectorAll("option")) !== optionsText(select.options)) {
      select.replaceChildren(fresh);
    }
    select.value = value;
  }

  function optionsText(options) {
    return Array.prototype.map.call(options, function (option) {
      return JSON.stringify([option.value, option.textContent]);
    }).join(",");
  }

  function redraw() {
    window.clearTimeout(timer);
    var number = ++latest;
    if (pending) {
      pending.abort();
    }
    pending = new AbortController();
    var address = listAddress();
    var url = new URL(address, window.location.href);
    url.searchParams.set("fragment", "list");
    if (projectChanged) {
      url.searchParams.set("changed", "project");
    }
    list.classList.add("is-loading");
    list.setAttribute("aria-busy", "true");
    window.fetch(url.pathname + url.search, { signal: pending.signal, headers: { Accept: "text/html" } })
      .then(function (response) {
        if (response.redirected && new URL(response.url).pathname !== url.pathname) {
          window.location.assign(address); // signed out meanwhile: the page shows where to go
          return null;
        }
        return response.ok ? response.text() : Promise.reject(new Error(String(response.status)));
      })
      .then(function (text) {
        if (text === null || number !== latest) {
          return;
        }
        var fresh = listOf(text);
        if (!fresh) {
          throw new Error("no list");
        }
        putInPlace(fresh);
        if (sizeChosen) { // the size was drawn anew: the focus goes back to it (the review of plan 50, I-3)
          sizeChosen = false;
          var size = document.getElementById("list-size");
          if (size) {
            size.focus();
          }
        }
        refreshTags();
        countChosen();  // a tag the project does not have is gone from the choice
        forgetError();
        projectChanged = false;
        settle();
      })
      .catch(function (error) {
        if (number !== latest || (error && error.name === "AbortError")) {
          return;
        }
        settle();
        showError();
      });
  }

  // The phone's Filters says how many filters are chosen (the review of the GUI, 4. 12.), as the page drew it.
  function countChosen() {
    var count = form.querySelector("[data-filters-count]");
    if (!count) {
      return;
    }
    var chosen = 0;
    form.querySelectorAll("select").forEach(function (field) {
      if (field.selectedIndex > 0) {
        chosen += 1;
      }
    });
    count.textContent = chosen ? " (" + chosen + ")" : "";
    count.parentElement.toggleAttribute("data-chosen", chosen > 0);
  }

  function setUpFilters() {
    if (!form || !list) {
      return;
    }
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      redraw();
    });
    form.addEventListener("change", function (event) {
      if (event.target.matches("select")) {
        countChosen();
        if (event.target.name === "project") {
          projectChanged = true;
        }
        redraw();
      }
    });
    // The size at the bottom of the list: a new size redraws it from its first page (the list is drawn anew, so
    // the page listens for it).
    document.addEventListener("change", function (event) {
      if (event.target.matches("[data-list-size] select[name='per']")) {
        sizeChosen = document.activeElement === event.target;
        redraw();
      }
    });
    // compositionend: a letter made of two keys (a dead key, another script) says input before it is whole
    ["input", "compositionend"].forEach(function (name) {
      form.addEventListener(name, function (event) {
        if (event.target.matches("input[type='search']") && !event.isComposing) {
          window.clearTimeout(timer);
          timer = window.setTimeout(redraw, QUIET_FOR);
        }
      });
    });
  }

  setUpFilters();
})();
