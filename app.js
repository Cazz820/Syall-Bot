/* Small helpers. Kept in a separate file so the page can forbid inline scripts (see the Content-Security-Policy). */
document.addEventListener("submit", function (e) {
  var msg = e.target.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) e.preventDefault();
});
document.addEventListener("change", function (e) {
  if (e.target.hasAttribute("data-autosubmit") && e.target.form) e.target.form.submit();
});
