// Picks light or dark before the page is painted, so there is no flash of the wrong colours.
// First visit is light; the computer's dark setting is ignored on purpose. Kept as a file of its own
// because the dashboard's CSP (script-src 'self') blocks inline scripts. Mirrors src/theme.ts.
(function () {
  var theme = "light";
  try {
    if (localStorage.getItem("az-theme") === "dark") theme = "dark";
  } catch (e) {
    // storage blocked: stay light
  }
  document.documentElement.setAttribute("data-theme", theme);
})();
