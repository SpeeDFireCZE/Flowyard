// SPDX-License-Identifier: AGPL-3.0-or-later
// A form's pages and conditions (plan 44; templates/form.html): one page at a time with Back and Next (Next checks
// the page's fields first; Enter in a field is Next too), Send on the last; a page with nothing on it but hidden
// fields is passed over; a field with a condition shows only while the earlier field it names has that value (hidden,
// it is turned off, so it is neither required nor sent). A refused send opens the page of its first problem. Without
// this script every page and field shows and the server applies the conditions.
//
// Back after a send (plan 83; the owner, 26. 12. 2026): the pages after it say here what became of it. While its run works
// Back leads to the page that waits for it again, or whoever sent it would never see what comes out. Once the run has ended
// the form is loaded anew, for another send: empty (on a shared computer the next person read the answers), and with a
// check of its own. A send whose answer never came stays as it was typed, and sent again it is the same send.
(function () {
  "use strict";
  // Kept of the last send of the form at an address: "?<its page's id>" until it is answered, the address of its waiting
  // page while the run works, "ended" once it has ended.
  var SENT = "flowyard:sent:";

  function remember(address, what) {
    try {
      if (what) window.sessionStorage.setItem(SENT + address, what);
      else window.sessionStorage.removeItem(SENT + address);
    } catch (e) { /* storage refused: Back shows what the browser kept */ }
  }

  function remembered(address) {
    try { return window.sessionStorage.getItem(SENT + address) || ""; } catch (e) { return ""; }
  }

  var after = document.querySelector("[data-form-of]");
  if (after) {
    remember(after.getAttribute("data-form-of"),
             after.getAttribute("data-form-state") === "working" ? window.location.pathname : "ended");
  }
  var form = document.querySelector("form[data-form]");
  if (!form) return;
  // a field may be named elements: then form.elements is that field
  var elements = Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, "elements").get.call(form);
  var pages = Array.prototype.slice.call(form.querySelectorAll("[data-form-page]"));
  var actions = form.querySelector(".form-actions");
  var current = 0;

  // a hidden (turned off) field is empty for the conditions after it, as the server counts it (runs/form_sends.py)
  function valueOf(name) {
    var found = elements.namedItem(name);  // or length or item, as elements' own are
    if (!found) return "";
    var one = found.length !== undefined && !found.tagName ? found[found.length - 1] : found;
    if (one.disabled) return "";
    if (one.type === "checkbox") return one.checked ? "on" : "";
    return String(one.value || "").trim();
  }

  // what looks the same is the same (plan 95), as the server has it (flowyard/engine/alike.py)
  function shaped(text) {
    return (text.length > 1000 ? text : text.normalize("NFC")).replace(/[\u00a0\u202f\u2007\u2009]/g, " ").replace(/\r\n/g, "\n");
  }

  // a field shown by a condition on an earlier one (plan 76), as the server reads it (flowyard/form_conditions.py;
  // both read form_conditions.cases.json)
  function holds(operator, value, wanted) {
    value = shaped(value);
    wanted = shaped(wanted);
    switch (operator) {
      case "not_equals": return value.trim() !== wanted.trim();
      case "contains": return value.indexOf(wanted) !== -1;
      case "not_contains": return value.indexOf(wanted) === -1;
      case "starts_with": return value.slice(0, wanted.length) === wanted;
      case "ends_with": return wanted.length === 0 || value.slice(-wanted.length) === wanted;
      case "is_empty": return value.trim() === "";
      case "is_not_empty": return value.trim() !== "";
      default: return value.trim() === wanted.trim();
    }
  }

  function applyConditions() {
    // in order, so a field shown by a hidden one is hidden too
    form.querySelectorAll("[data-show-field]").forEach(function (wrapper) {
      var shown = holds(wrapper.getAttribute("data-show-op") || "equals", valueOf(wrapper.getAttribute("data-show-field")),
                        wrapper.getAttribute("data-show-is") || "");
      wrapper.hidden = !shown;
      wrapper.querySelectorAll("input, select, textarea").forEach(function (input) { input.disabled = !shown; });
    });
    buttons();
  }

  // The next page (step 1) or the one before (-1) that has something to show, or null.
  function pageFrom(step) {
    for (var at = current + step; at >= 0 && at < pages.length; at += step) {
      var fields = pages[at].querySelectorAll(".form-field");
      if (!fields.length || pages[at].querySelector(".form-field:not([hidden])")) return at;
    }
    return null;
  }

  // Next while a page comes, Send on the last one; an answer may make another page the last.
  function buttons() {
    if (pages.length < 2) return;
    var last = pageFrom(1) === null;
    if (actions) actions.hidden = !last;
    var next = pages[current].querySelector("[data-form-next]");
    var back = pages[current].querySelector("[data-form-back]");
    if (next) next.hidden = last;
    if (back) back.hidden = pageFrom(-1) === null;
  }

  function goOn() {
    if (pageValid()) show(pageFrom(1), true);
  }

  function show(index, focus) {
    if (pages.length < 2) return;
    current = Math.max(0, Math.min(index, pages.length - 1));
    pages.forEach(function (page, at) { page.hidden = at !== current; });
    buttons();
    if (focus) {
      var first = pages[current].querySelector("legend, input:not([disabled]), select:not([disabled]), textarea:not([disabled])");
      if (first && first.tagName === "LEGEND") first.setAttribute("tabindex", "-1");
      if (first) first.focus();
      pages[current].scrollIntoView({ block: "start" });
    }
  }

  function pageValid() {
    var fields = pages[current].querySelectorAll("input, select, textarea");
    for (var index = 0; index < fields.length; index += 1) {
      if (fields[index].willValidate && !fields[index].checkValidity()) {
        fields[index].reportValidity();
        return false;
      }
    }
    return true;
  }

  // a field the browser finds wrong on a page not shown: that page opens, so the browser can point at it
  form.addEventListener("invalid", function (event) {
    var page = event.target.closest("[data-form-page]");
    if (page && page.hidden) show(pages.indexOf(page), false);
  }, true);
  form.addEventListener("input", applyConditions);
  form.addEventListener("change", applyConditions);
  // Enter sends a form by its button also when the button is hidden: on a page before the last it is Next
  form.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.isComposing || !event.target.matches("input:not([type=file])") ||
        pages.length < 2 || pageFrom(1) === null) return;
    event.preventDefault();
    goOn();
  });

  // files over the instance's limit are said here: sent, they would come back as a page without what was typed
  form.addEventListener("change", function (event) {
    var size = 0, last = null;
    form.querySelectorAll("input[type=file]").forEach(function (input) {
      input.setCustomValidity("");
      if (input.disabled || !input.files.length) return;  // hidden by a condition: not sent
      Array.prototype.forEach.call(input.files, function (file) { size += file.size; });
      last = input;
    });
    if (size > Number(form.getAttribute("data-files-max"))) {
      var chosen = event.target.type === "file" ? event.target : last;
      chosen.setCustomValidity(form.getAttribute("data-files-too-big"));
      if (chosen === event.target) chosen.reportValidity();
    }
  });
  form.addEventListener("click", function (event) {
    var button = event.target.closest("[data-form-next], [data-form-back]");
    if (!button) return;
    if (button.hasAttribute("data-form-next")) goOn();
    else show(pageFrom(-1), true);
  });
  // a link of the problems' summary to a field on another page opens that page
  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[href^='#field-form-']");
    if (!link) return;
    var target = document.getElementById(link.getAttribute("href").slice(1));
    var page = target && target.closest("[data-form-page]");
    if (page) show(pages.indexOf(page), false);
  });

  // The browser's check (plan 44; runs/form_checks.py): a number whose SHA-256 of "<challenge>:<number>" begins with
  // the asked zero bits, worked out a slice at a time so the page stays usable; Send waits for it.
  var K = [0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1,
    0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d,
    0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
    0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
    0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3,
    0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb,
    0xbef9a3f7, 0xc67178f2];
  var W = new Array(64);

  function bytesOf(text) {  // the challenge and the number are ASCII
    var bytes = [];
    for (var index = 0; index < text.length; index += 1) bytes.push(text.charCodeAt(index) & 0xff);
    return bytes;
  }

  // the first 32 bits of SHA-256 of `bytes` (all the check needs)
  function firstWord(bytes) {
    var length = bytes.length;
    var padded = bytes.concat([0x80]);
    while (padded.length % 64 !== 56) padded.push(0);
    var bits = length * 8;
    padded.push(0, 0, 0, 0, (bits >>> 24) & 0xff, (bits >>> 16) & 0xff, (bits >>> 8) & 0xff, bits & 0xff);
    var h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    for (var block = 0; block < padded.length; block += 64) {
      for (var t = 0; t < 16; t += 1) {
        var at = block + t * 4;
        W[t] = (padded[at] << 24) | (padded[at + 1] << 16) | (padded[at + 2] << 8) | padded[at + 3];
      }
      for (t = 16; t < 64; t += 1) {
        var x = W[t - 15], y = W[t - 2];
        var s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
        var s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
        W[t] = (W[t - 16] + s0 + W[t - 7] + s1) | 0;
      }
      var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
      for (t = 0; t < 64; t += 1) {
        var S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var temp1 = (k + S1 + ((e & f) ^ (~e & g)) + K[t] + W[t]) | 0;
        var S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var temp2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        k = g; g = f; f = e; e = (d + temp1) | 0; d = c; c = b; b = a; a = (temp1 + temp2) | 0;
      }
      h[0] = (h[0] + a) | 0; h[1] = (h[1] + b) | 0; h[2] = (h[2] + c) | 0; h[3] = (h[3] + d) | 0;
      h[4] = (h[4] + e) | 0; h[5] = (h[5] + f) | 0; h[6] = (h[6] + g) | 0; h[7] = (h[7] + k) | 0;
    }
    return h[0] >>> 0;
  }

  var check = form.querySelector("[data-pow]");
  var checkDone = !check;
  var sendWhenDone = false;
  if (check) {
    var challenge = elements.namedItem("pow_challenge").value;
    var needed = Math.min(32, Number(check.getAttribute("data-pow-bits")) || 18);
    var status = check.querySelector("[data-pow-status]");
    var prefix = bytesOf(challenge + ":");
    var nonce = 0;
    if (status) status.textContent = check.getAttribute("data-pow-working") || status.textContent;
    var work = function () {
      var until = Date.now() + 40;
      while (Date.now() < until) {
        for (var step = 0; step < 500; step += 1, nonce += 1) {
          if (firstWord(prefix.concat(bytesOf(String(nonce)))) >>> (32 - needed) === 0) {
            elements.namedItem("pow_nonce").value = String(nonce);
            checkDone = true;
            if (status) status.textContent = check.getAttribute("data-pow-done") || "";
            if (sendWhenDone) (form.requestSubmit ? form.requestSubmit() : form.submit());
            return;
          }
        }
      }
      window.setTimeout(work, 0);
    };
    window.setTimeout(work, 0);
    form.addEventListener("submit", function (event) {
      if (checkDone) return;
      event.preventDefault();
      sendWhenDone = true;
      if (status) status.textContent = check.getAttribute("data-pow-wait") || status.textContent;
    });
  }

  // One page is one send (runs/form_sends.py id_of): the second click of a double one is dropped here.
  var address = form.getAttribute("action") || "";
  var pageId = elements.namedItem("form_page");
  var sentAt = 0;
  form.addEventListener("submit", function (event) {
    if (event.defaultPrevented) return;
    if (Date.now() - sentAt < 2000) {
      event.preventDefault();
      return;
    }
    sentAt = Date.now();
    remember(address, "?" + pageId.value);
  });

  function cameBack(event) {
    var how = window.performance && performance.getEntriesByType ? performance.getEntriesByType("navigation")[0] : null;
    return event.persisted || Boolean(how && how.type === "back_forward");
  }

  // The waiting page is the next one of the history; where there is none (a copied tab) its address opens it.
  function goToWaitingPage(where) {
    window.history.forward();
    var going = window.setTimeout(function () { window.location.replace(where); }, 1000);
    window.addEventListener("pagehide", function () { window.clearTimeout(going); }, { once: true });
  }

  function newId() {
    return Array.prototype.map.call(window.crypto.getRandomValues(new Uint8Array(16)),
                                    function (one) { return one.toString(16); }).join("-");
  }

  window.addEventListener("pageshow", function (event) {
    var sent = cameBack(event) ? remembered(address) : "";
    var waits = sent.indexOf(address + "/sent/") === 0;
    sentAt = 0;
    form.hidden = waits || sent === "ended";  // another page comes in its place
    remember(address, waits ? "ended" : "");  // should the waiting page not open, the next Back asks for a new form
    if (waits) {
      goToWaitingPage(sent);
    } else if (sent === "ended") {
      window.location.replace(window.location.pathname + window.location.search);  // with a # it would load nothing
    } else if (sent) {  // never answered: sent again it is the same send
      pageId.value = sent.slice(1);
    } else if (window.crypto) {  // another send, also from a page that the browser kept
      pageId.value = newId();
    }
  });

  applyConditions();
  if (pages.length > 1) {
    form.querySelectorAll("[data-form-pager]").forEach(function (pager) { pager.hidden = false; });
    var asked = form.getAttribute("data-first-problem-page");
    show(asked === null ? 0 : Number(asked), false);
  }
})();
