// The admin interface's behavior. Everything is wired here rather than in
// inline on* attributes so the relay can keep a strict Content-Security-
// Policy (script-src 'self').
(function () {
  "use strict";

  var root = document.documentElement;
  var $ = function (sel, ctx) { return (ctx || document).querySelector(sel); };
  var $$ = function (sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); };

  // ── Light or dark ────────────────────────────────────────────────────
  // theme.js set the theme before paint; this keeps the controls, and a
  // "Follow system" choice, in step with it.
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function getPref() {
    try { return localStorage.getItem("relay-theme") || "system"; } catch (e) { return "system"; }
  }
  function applyTheme(pref) {
    var dark = pref === "dark" || (pref === "system" && media && media.matches);
    root.setAttribute("data-theme", dark ? "dark" : "light");
    root.setAttribute("data-theme-pref", pref);
    $$("[data-theme-pref]").forEach(function (b) {
      if (b === root) return;
      b.setAttribute("aria-checked", b.getAttribute("data-theme-pref") === pref ? "true" : "false");
    });
  }
  function setPref(pref) {
    try { localStorage.setItem("relay-theme", pref); } catch (e) {}
    applyTheme(pref);
  }
  applyTheme(getPref());
  if (media && media.addEventListener) {
    media.addEventListener("change", function () { if (getPref() === "system") applyTheme("system"); });
  }
  $$("button[data-theme-pref]").forEach(function (b) {
    b.addEventListener("click", function () { setPref(b.getAttribute("data-theme-pref")); });
  });
  $$("[data-theme-toggle]").forEach(function (b) {
    b.addEventListener("click", function () {
      setPref(root.getAttribute("data-theme") === "dark" ? "light" : "dark");
    });
  });

  // ── Dialogs ──────────────────────────────────────────────────────────
  var openStack = [];
  var FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

  function isLocked(modal) { return modal.hasAttribute("data-locked"); }

  function openModal(modal, focusEl) {
    if (!modal) return;
    if (openStack.indexOf(modal) === -1) {
      modal._returnFocus = document.activeElement;
      openStack.push(modal);
    }
    modal.classList.add("open");
    modal.setAttribute("aria-hidden", "false");
    root.classList.add("modal-open");
    var target = focusEl || $(FOCUSABLE, $(".modal-panel", modal));
    if (target) setTimeout(function () { target.focus({ preventScroll: true }); }, 30);
  }

  function closeModal(modal, force) {
    if (!modal || (!force && isLocked(modal))) return;
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
    openStack = openStack.filter(function (m) { return m !== modal; });
    if (!openStack.length) root.classList.remove("modal-open");
    if (modal.id === "settings-modal" && /^#settings/.test(location.hash)) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    if (modal._returnFocus && modal._returnFocus.focus) modal._returnFocus.focus({ preventScroll: true });
  }

  $$(".modal").forEach(function (modal) {
    $$("[data-close]", modal).forEach(function (el) {
      el.addEventListener("click", function () { closeModal(modal); });
    });
  });

  document.addEventListener("keydown", function (e) {
    var top = openStack[openStack.length - 1];
    if (!top) return;
    if (e.key === "Escape") { closeModal(top); return; }
    if (e.key !== "Tab") return;
    // Keep Tab inside the open dialog.
    var items = $$(FOCUSABLE, $(".modal-panel", top)).filter(function (el) { return el.offsetParent !== null; });
    if (!items.length) return;
    var first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { last.focus(); e.preventDefault(); }
    else if (!e.shiftKey && document.activeElement === last) { first.focus(); e.preventDefault(); }
  });

  // ── Settings ─────────────────────────────────────────────────────────
  var settings = $("#settings-modal");
  var phone = window.matchMedia ? window.matchMedia("(max-width: 720px)") : null;

  function showPane(name) {
    if (!settings) return null;
    var pane = $('.settings-pane[data-pane="' + name + '"]', settings);
    if (!pane) {
      name = settings.getAttribute("data-default-pane") || "account";
      pane = $('.settings-pane[data-pane="' + name + '"]', settings);
    }
    $$(".settings-pane", settings).forEach(function (p) { p.classList.toggle("active", p === pane); });
    $$(".settings-tab", settings).forEach(function (t) {
      var on = t.getAttribute("data-tab") === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
    });
    $(".settings-pane-title", settings).textContent = pane.getAttribute("data-title") || "Settings";
    var body = $(".settings-body", settings);
    if (body) body.scrollTop = 0;
    settings.classList.add("settings-show-pane");
    if (!settings.hasAttribute("data-locked")) {
      history.replaceState(null, "", location.pathname + location.search + "#settings/" + name);
    }
    return pane;
  }

  function openSettings(name) {
    if (!settings) return;
    closeMenu();
    var explicit = !!name;
    var pane = showPane(name || (settings.getAttribute("data-default-pane") || "account"));
    // On a phone the list and the section are two screens: the gear opens
    // the list, a named section opens straight onto it.
    if (phone && phone.matches && !explicit) settings.classList.remove("settings-show-pane");
    var focusEl = pane && $$("input:not([type=hidden]):not([readonly]), select", pane)
      .filter(function (el) { return el.offsetParent !== null; })[0];
    openModal(settings, (phone && phone.matches) ? null : focusEl);
  }

  if (settings) {
    $$(".settings-tab", settings).forEach(function (t) {
      t.addEventListener("click", function () { showPane(t.getAttribute("data-tab")); });
    });
    // Up and down move between sections, as in a list of tabs.
    $(".settings-tabs", settings).addEventListener("keydown", function (e) {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      var tabs = $$(".settings-tab", settings);
      var i = tabs.indexOf(document.activeElement);
      if (i === -1) return;
      var next = tabs[(i + (e.key === "ArrowDown" ? 1 : tabs.length - 1)) % tabs.length];
      next.focus(); next.click(); e.preventDefault();
    });
    var back = $(".settings-back", settings);
    if (back) back.addEventListener("click", function () { settings.classList.remove("settings-show-pane"); });
  }

  $$("[data-open-settings]").forEach(function (b) {
    b.addEventListener("click", function () { openSettings(b.getAttribute("data-open-settings") || ""); });
  });

  // Sections that became pages: an old #settings/<section> link goes there.
  var MOVED = { smtp: "/smtp", "api-key": "/api-key", test: "/test" };

  // Coming back from a save (#settings/<section>), or the locked page.
  (function () {
    if (!settings) return;
    var m = location.hash.match(/^#settings(?:\/([\w-]+))?$/);
    if (m && MOVED[m[1]] && !settings.hasAttribute("data-locked")) { location.replace(MOVED[m[1]]); return; }
    if (m) { openSettings(m[1] || ""); return; }
    if (document.body.classList.contains("settings-open-on-load")) {
      openSettings(location.hash.replace("#", "") || settings.getAttribute("data-default-pane"));
    }
  })();
  // A link to #settings/<section> on the same page opens it too.
  window.addEventListener("hashchange", function () {
    var m = settings && location.hash.match(/^#settings(?:\/([\w-]+))?$/);
    if (m) openSettings(m[1] || "");
  });

  // ── Confirm before a destructive submit ──────────────────────────────
  var confirmModal = $("#confirm-modal");
  var pendingForm = null;
  $$("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (!confirmModal) { if (window.confirm(form.dataset.confirm)) form.submit(); return; }
      pendingForm = form;
      $("#confirm-title", confirmModal).textContent = form.dataset.confirmTitle || "Are you sure?";
      $("#confirm-msg", confirmModal).textContent = form.dataset.confirm;
      $("#confirm-ok", confirmModal).textContent = form.dataset.confirmOk || "Confirm";
      var primary = form.dataset.confirmTone === "primary";
      $("#confirm-ok", confirmModal).className = "btn " + (primary ? "btn-primary" : "btn-danger");
      confirmModal.classList.toggle("is-primary", primary);
      openModal(confirmModal, $("[data-close].btn", confirmModal));
    });
  });
  if (confirmModal) {
    $("#confirm-ok", confirmModal).addEventListener("click", function () {
      var f = pendingForm;
      pendingForm = null;
      closeModal(confirmModal);
      if (f) f.submit();
    });
  }

  // ── Secret fields: show and copy ─────────────────────────────────────
  $$("button[data-reveal]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = document.getElementById(btn.dataset.reveal);
      if (!input) return;
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.classList.toggle("is-shown", show);
      btn.setAttribute("aria-label", show ? "Hide the key" : "Show the key");
      btn.title = show ? "Hide" : "Show";
    });
  });
  $$("button[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var el = document.getElementById(btn.dataset.copy);
      if (!el || !navigator.clipboard) return;
      // A field, or a list of recovery codes.
      var text = el.matches("ul") ? $$("li", el).map(function (li) { return li.textContent; }).join("\n") : el.value;
      navigator.clipboard.writeText(text).then(function () {
        btn.classList.add("is-done");
        btn.title = "Copied";
        setTimeout(function () { btn.classList.remove("is-done"); btn.title = "Copy"; }, 1600);
      });
    });
  });

  // ── Phone menu ───────────────────────────────────────────────────────
  function closeMenu() { root.classList.remove("menu-open"); }
  $$("[data-menu-toggle]").forEach(function (b) {
    b.addEventListener("click", function () { root.classList.toggle("menu-open"); });
  });
  $$("[data-menu-close]").forEach(function (b) { b.addEventListener("click", closeMenu); });

  // ── Messages ─────────────────────────────────────────────────────────
  // A confirmation fades after a few seconds; a failure stays until closed.
  function dismiss(flash) {
    if (!flash || flash.classList.contains("flash-hide")) return;
    flash.classList.add("flash-hide");
    setTimeout(function () { flash.remove(); }, 260);
  }
  function wireFlash(flash) {
    var close = $(".flash-close", flash);
    if (close) close.addEventListener("click", function () { dismiss(flash); });
    if (!flash.classList.contains("flash-danger")) setTimeout(function () { dismiss(flash); }, 5000);
  }
  $$(".flash").forEach(wireFlash);
  // A failure that comes without a page load (account.js), in place of the one
  // before it. Without a message, that one only goes.
  window.relayFlash = function (message) {
    $$(".flashes .flash-danger").forEach(dismiss);
    if (!message) return;
    var flash = $("#flash-tpl").content.firstElementChild.cloneNode(true);
    $(".flash-msg", flash).textContent = message;
    wireFlash(flash);
    $(".flashes").appendChild(flash);
  };

  // Transitions only after the first paint, so nothing animates on load.
  requestAnimationFrame(function () { root.classList.add("ready"); });
})();
