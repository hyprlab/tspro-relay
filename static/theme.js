// Light or dark, set before the first paint so the page never flashes the
// wrong one. Loaded as a blocking script in <head> because the CSP forbids
// inline scripts. The choice is per browser: "system" (the default), "light"
// or "dark", kept in localStorage. app.js keeps it in step afterwards.
(function () {
  "use strict";
  var pref = "system";
  try { pref = localStorage.getItem("relay-theme") || "system"; } catch (e) {}
  var dark = pref === "dark" || (pref !== "light" && window.matchMedia &&
             window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  document.documentElement.setAttribute("data-theme-pref", pref);
})();
