// Light or dark, decided before the first paint so there is no flash. A file, not inline: the CSP allows
// no inline script. The visitor's own choice wins; without one the page follows the device.
(function () {
  var theme = null;
  try {
    theme = localStorage.getItem("desk-theme");
  } catch (e) {
    // Storage is blocked: the device decides on each visit.
  }
  if (theme !== "light" && theme !== "dark") theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", theme);
})();
